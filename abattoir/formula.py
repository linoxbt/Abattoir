"""Excel formula parser: openpyxl tokens -> a small AST.

One parser serves both the dependency graph (which references a formula reads,
with the range text as written) and the compiled engine (how to evaluate it),
so the two can never disagree about a formula's precedents.

Grammar (Excel precedence, lowest first):
    comparison := concat (("=" | "<>" | "<" | ">" | "<=" | ">=") concat)*
    concat     := additive ("&" additive)*
    additive   := mult (("+" | "-") mult)*
    mult       := power (("*" | "/") power)*
    power      := postfix ("^" postfix)*          # left-associative, as in Excel
    postfix    := unary ("%")*
    unary      := ("+" | "-") unary | primary     # binds tighter than ^: -2^2 = 4
    primary    := number | text | logical | error | reference | name
                | FUNC( [comparison ("," comparison)*] ) | "(" comparison ")"
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator

from openpyxl.formula.tokenizer import Token, Tokenizer
from openpyxl.utils.cell import column_index_from_string, get_column_letter


class FormulaError(Exception):
    """The formula uses syntax outside the supported subset (or is malformed)."""


# --------------------------------------------------------------------------- AST


@dataclass(frozen=True, slots=True)
class Num:
    value: float


@dataclass(frozen=True, slots=True)
class Str:
    value: str


@dataclass(frozen=True, slots=True)
class Bool:
    value: bool


@dataclass(frozen=True, slots=True)
class Err:
    code: str  # "#DIV/0!"


@dataclass(frozen=True, slots=True)
class CellRef:
    ref: str  # "Sheet!A1"
    text: str  # as written, e.g. "Assumptions!$B$3" or "ScenarioMult"


@dataclass(frozen=True, slots=True)
class RangeRef:
    sheet: str
    r1: int
    c1: int
    r2: int
    c2: int
    text: str  # as written, e.g. "F11:F13"

    def cells(self) -> list[str]:
        return [f"{self.sheet}!{get_column_letter(c)}{r}"
                for r in range(self.r1, self.r2 + 1) for c in range(self.c1, self.c2 + 1)]

    @property
    def shape(self) -> tuple[int, int]:
        return self.r2 - self.r1 + 1, self.c2 - self.c1 + 1


@dataclass(frozen=True, slots=True)
class Unary:
    op: str
    operand: "Node"


@dataclass(frozen=True, slots=True)
class Postfix:
    op: str
    operand: "Node"


@dataclass(frozen=True, slots=True)
class Binary:
    op: str
    left: "Node"
    right: "Node"


@dataclass(frozen=True, slots=True)
class Call:
    name: str  # upper-case, without "_xlfn." prefix
    args: tuple["Node", ...]


@dataclass(frozen=True, slots=True)
class MissingArg:
    """An omitted function argument, e.g. the middle one in IF(A1,,2)."""


MISSING = MissingArg()

Node = Num | Str | Bool | Err | CellRef | RangeRef | Unary | Postfix | Binary | Call | MissingArg


# --------------------------------------------------------------------------- context


@dataclass
class ParseContext:
    """What the parser needs to resolve references.

    names: defined names, upper-cased -> {scope sheet or None (workbook scope): target text}
    dims:  sheet -> (max_row, max_col), used to clip whole-row/column references
    """

    sheets: list[str]
    names: dict[str, dict[str | None, str]] = field(default_factory=dict)
    dims: dict[str, tuple[int, int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._by_upper = {s.upper(): s for s in self.sheets}

    def canonical_sheet(self, name: str) -> str:
        try:
            return self._by_upper[name.upper()]
        except KeyError:
            raise FormulaError(f"reference to unknown sheet {name!r}") from None

    def resolve_name(self, name: str, sheet: str) -> str:
        scopes = self.names.get(name.upper())
        if not scopes:
            raise FormulaError(f"unknown name {name!r}")
        target = scopes.get(sheet, scopes.get(None))
        if target is None:
            target = next(iter(scopes.values()))
        return target


# --------------------------------------------------------------------------- references

_SHEET_SPLIT = re.compile(r"^(?:(?P<sheet>'(?:[^']|'')+'|[^'!]+)!)?(?P<body>.+)$")
_CELL = r"\$?([A-Za-z]{1,3})\$?(\d+)"
_RE_CELL = re.compile(rf"^{_CELL}$")
_RE_AREA = re.compile(rf"^{_CELL}:{_CELL}$")
_RE_COLS = re.compile(r"^\$?([A-Za-z]{1,3}):\$?([A-Za-z]{1,3})$")
_RE_ROWS = re.compile(r"^\$?(\d+):\$?(\d+)$")
_RE_NAME = re.compile(r"^[A-Za-z_\\][A-Za-z0-9_.\\]*$")


def parse_reference(text: str, sheet: str, ctx: ParseContext, _depth: int = 0) -> CellRef | RangeRef:
    """Resolve one reference operand (cell, area, whole rows/columns or a defined name)."""
    if _depth > 5:
        raise FormulaError(f"defined name nesting too deep at {text!r}")
    if text.startswith("[") or "]" in text.split("!")[0]:
        raise FormulaError(f"external workbook reference {text!r}")
    m = _SHEET_SPLIT.match(text)
    if not m:
        raise FormulaError(f"cannot parse reference {text!r}")
    raw_sheet, body = m.group("sheet"), m.group("body")
    if raw_sheet is not None:
        if raw_sheet.startswith("'"):
            raw_sheet = raw_sheet[1:-1].replace("''", "'")
        target_sheet = ctx.canonical_sheet(raw_sheet)
    else:
        target_sheet = sheet
    if ":" in body and "!" in body:
        raise FormulaError(f"3-D or multi-sheet range {text!r}")

    if mc := _RE_CELL.match(body):
        return CellRef(f"{target_sheet}!{mc.group(1).upper()}{mc.group(2)}", text)
    if ma := _RE_AREA.match(body):
        c1, r1 = column_index_from_string(ma.group(1).upper()), int(ma.group(2))
        c2, r2 = column_index_from_string(ma.group(3).upper()), int(ma.group(4))
        r1, r2 = min(r1, r2), max(r1, r2)
        c1, c2 = min(c1, c2), max(c1, c2)
        if r1 == r2 and c1 == c2:
            return CellRef(f"{target_sheet}!{get_column_letter(c1)}{r1}", text)
        return RangeRef(target_sheet, r1, c1, r2, c2, text)
    if mcols := _RE_COLS.match(body):
        max_row = max(ctx.dims.get(target_sheet, (1, 1))[0], 1)
        c1, c2 = sorted((column_index_from_string(mcols.group(1).upper()),
                         column_index_from_string(mcols.group(2).upper())))
        return RangeRef(target_sheet, 1, c1, max_row, c2, text)
    if mrows := _RE_ROWS.match(body):
        max_col = max(ctx.dims.get(target_sheet, (1, 1))[1], 1)
        r1, r2 = sorted((int(mrows.group(1)), int(mrows.group(2))))
        return RangeRef(target_sheet, r1, 1, r2, max_col, text)
    if raw_sheet is None and _RE_NAME.match(body):
        target = ctx.resolve_name(body, sheet).lstrip("=")
        resolved = parse_reference(target, sheet, ctx, _depth + 1)
        # Keep the name as the written text so the graph shows what the author typed.
        if isinstance(resolved, CellRef):
            return CellRef(resolved.ref, text)
        return RangeRef(resolved.sheet, resolved.r1, resolved.c1, resolved.r2, resolved.c2, text)
    raise FormulaError(f"unsupported reference {text!r}")


# Aggregates that skip blank cells: a range argument past its sheet's used area gives the same result cut
# back to it, so SUM(A1:XFD1048576) reads a few cells, not seventeen billion (final review FR-1). Nothing
# else is trimmed (ROWS, INDEX, SUMPRODUCT, COUNTBLANK... depend on the range's true size); a huge range
# there is refused by the dependency graph's cap instead of being silently changed.
TRIMMABLE = frozenset({"SUM", "MIN", "MAX", "AVERAGE", "PRODUCT", "COUNT", "COUNTA"})


def trim_range(r: RangeRef, ctx: ParseContext) -> CellRef | RangeRef:
    rows, cols = ctx.dims.get(r.sheet, (r.r2, r.c2))
    r2, c2 = max(min(r.r2, rows), r.r1), max(min(r.c2, cols), r.c1)
    if (r2, c2) == (r.r2, r.c2):
        return r
    if r.r1 == r2 and r.c1 == c2:
        return CellRef(f"{r.sheet}!{get_column_letter(r.c1)}{r.r1}", r.text)
    return RangeRef(r.sheet, r.r1, r.c1, r2, c2, r.text)


# --------------------------------------------------------------------------- parser

_COMPARE = {"=", "<>", "<", ">", "<=", ">="}


class _Parser:
    def __init__(self, formula: str, sheet: str, ctx: ParseContext):
        try:
            tokens = Tokenizer(formula).items
        except Exception as e:  # noqa: BLE001 - openpyxl raises bare errors on malformed input
            raise FormulaError(f"cannot tokenize {formula!r}: {e}") from e
        self.toks = [t for t in tokens if t.type != Token.WSPACE]
        self.i = 0
        self.sheet = sheet
        self.ctx = ctx
        self.formula = formula

    # token helpers
    def peek(self) -> Token | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self) -> Token:
        tok = self.peek()
        if tok is None:
            raise FormulaError(f"unexpected end of formula {self.formula!r}")
        self.i += 1
        return tok

    def at_op(self, kind: str, values: set[str] | str) -> bool:
        tok = self.peek()
        if tok is None or tok.type != kind:
            return False
        return tok.value in values if isinstance(values, set) else tok.value == values

    # grammar
    def parse(self) -> Node:
        node = self.comparison()
        if self.peek() is not None:
            raise FormulaError(f"unexpected token {self.peek().value!r} in {self.formula!r}")
        return node

    def comparison(self) -> Node:
        node = self.concat()
        while self.at_op(Token.OP_IN, _COMPARE):
            op = self.take().value
            node = Binary(op, node, self.concat())
        return node

    def concat(self) -> Node:
        node = self.additive()
        while self.at_op(Token.OP_IN, "&"):
            self.take()
            node = Binary("&", node, self.additive())
        return node

    def additive(self) -> Node:
        node = self.mult()
        while self.at_op(Token.OP_IN, {"+", "-"}):
            op = self.take().value
            node = Binary(op, node, self.mult())
        return node

    def mult(self) -> Node:
        node = self.power()
        while self.at_op(Token.OP_IN, {"*", "/"}):
            op = self.take().value
            node = Binary(op, node, self.power())
        return node

    def power(self) -> Node:
        node = self.postfix()
        while self.at_op(Token.OP_IN, "^"):
            self.take()
            node = Binary("^", node, self.postfix())
        return node

    def postfix(self) -> Node:
        node = self.unary()
        while self.at_op(Token.OP_POST, "%"):
            self.take()
            node = Postfix("%", node)
        return node

    def unary(self) -> Node:
        if self.at_op(Token.OP_PRE, {"+", "-"}):
            op = self.take().value
            return Unary(op, self.unary())
        return self.primary()

    def primary(self) -> Node:
        tok = self.take()
        if tok.type == Token.OPERAND:
            if tok.subtype == Token.NUMBER:
                return Num(float(tok.value))
            if tok.subtype == Token.TEXT:
                return Str(tok.value[1:-1].replace('""', '"'))
            if tok.subtype == Token.LOGICAL:
                return Bool(tok.value.upper() == "TRUE")
            if tok.subtype == Token.ERROR:
                return Err(tok.value.upper())
            if tok.subtype == Token.RANGE:
                return parse_reference(tok.value, self.sheet, self.ctx)
        if tok.type == Token.FUNC and tok.subtype == Token.OPEN:
            name = tok.value[:-1].upper()
            for prefix in ("_XLFN._XLWS.", "_XLFN.", "_XLWS."):
                if name.startswith(prefix):
                    name = name[len(prefix):]
            args: list[Node] = []
            if self.at_op(Token.FUNC, ")") and self.peek().subtype == Token.CLOSE:
                self.take()
                return Call(name, ())
            while True:
                nxt = self.peek()
                if nxt is not None and nxt.type == Token.SEP and nxt.subtype == Token.ARG:
                    args.append(MISSING)  # empty argument, e.g. IF(A1,,2)
                    self.take()
                    continue
                if nxt is not None and nxt.type == Token.FUNC and nxt.subtype == Token.CLOSE:
                    args.append(MISSING)
                    self.take()
                    break
                args.append(self.comparison())
                sep = self.take()
                if sep.type == Token.SEP and sep.subtype == Token.ARG:
                    continue
                if sep.type == Token.FUNC and sep.subtype == Token.CLOSE:
                    break
                raise FormulaError(f"unexpected {sep.value!r} in arguments of {name} in {self.formula!r}")
            if name in TRIMMABLE:
                args = [trim_range(a, self.ctx) if isinstance(a, RangeRef) else a for a in args]
            return Call(name, tuple(args))
        if tok.type == Token.PAREN and tok.subtype == Token.OPEN:
            node = self.comparison()
            close = self.take()
            if not (close.type == Token.PAREN and close.subtype == Token.CLOSE):
                raise FormulaError(f"unbalanced parenthesis in {self.formula!r}")
            return node
        if tok.type == Token.ARRAY:
            raise FormulaError(f"array constants are not supported: {self.formula!r}")
        if tok.type == Token.SEP:
            raise FormulaError(f"union or array separators are not supported: {self.formula!r}")
        raise FormulaError(f"unexpected token {tok.value!r} in {self.formula!r}")


def parse(formula: str, sheet: str, ctx: ParseContext) -> Node:
    """Parse ``=...`` text written in ``sheet`` into an AST."""
    if not formula.startswith("="):
        raise FormulaError(f"not a formula: {formula!r}")
    return _Parser(formula, sheet, ctx).parse()


def references(node: Node) -> Iterator[CellRef | RangeRef]:
    """Every cell or range the formula reads, in source order."""
    if isinstance(node, (CellRef, RangeRef)):
        yield node
    elif isinstance(node, (Unary, Postfix)):
        yield from references(node.operand)
    elif isinstance(node, Binary):
        yield from references(node.left)
        yield from references(node.right)
    elif isinstance(node, Call):
        for a in node.args:
            yield from references(a)


def functions(node: Node) -> Iterator[str]:
    if isinstance(node, Call):
        yield node.name
        for a in node.args:
            yield from functions(a)
    elif isinstance(node, (Unary, Postfix)):
        yield from functions(node.operand)
    elif isinstance(node, Binary):
        yield from functions(node.left)
        yield from functions(node.right)


_FUNC_NAME = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(")


def function_names(formula: str) -> set[str]:
    """Cheap scan of function names (used before parsing, for the refusal list)."""
    names = set()
    for m in _FUNC_NAME.finditer(re.sub(r'"(?:[^"]|"")*"', '""', formula)):
        name = m.group(1).upper()
        for prefix in ("_XLFN._XLWS.", "_XLFN.", "_XLWS."):
            if name.startswith(prefix):
                name = name[len(prefix):]
        names.add(name)
    return names
