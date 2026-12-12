"""Recalculation engines (spec §8.5, DECISIONS D-004).

``CompiledEngine`` turns each formula AST into a Python closure, evaluates the
workbook once in topological order (the baseline) and then answers experiments
by recomputing only the formula cells downstream of the perturbed cells (and,
when outputs are given, upstream of the outputs). ``FormulasEngine`` wraps the
`formulas` library with the same interface; it is the reference oracle and the
fallback when a workbook uses a function outside the compiled subset.

Every call to ``run`` is one real recalculation and increments ``recalcs``;
nothing else touches the counter (§0.1 rule 2).

Value domain: float | str | bool | None (blank) | XLError.
"""

from __future__ import annotations

import math
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

from abattoir.formula import (MISSING, Binary, Bool, Call, CellRef, Err, MissingArg, Node, Num, Postfix,
                              RangeRef, Str, Unary)
from abattoir.graph import DependencyGraph
from abattoir.ingest import WorkbookData

# --------------------------------------------------------------------------- errors


class XLError:
    """An Excel error value. Instances are interned per code."""

    __slots__ = ("code",)
    _interned: dict[str, "XLError"] = {}

    def __new__(cls, code: str):
        if code not in cls._interned:
            obj = super().__new__(cls)
            obj.code = code
            cls._interned[code] = obj
        return cls._interned[code]

    def __repr__(self) -> str:
        return self.code

    def __reduce__(self):
        return (XLError, (self.code,))


DIV0, VALUE, NA, NUM_ERR, REF, NAME = (XLError(c) for c in ("#DIV/0!", "#VALUE!", "#N/A", "#NUM!", "#REF!", "#NAME?"))


class XLRaise(Exception):
    """Internal control flow: an error value propagating up a formula."""

    __slots__ = ("err",)

    def __init__(self, err: XLError):
        self.err = err


class Unsupported(Exception):
    """A formula uses something the compiled engine does not implement."""


Value = float | str | bool | None | XLError
Fn = Callable[[Mapping[str, Value]], Value]


# --------------------------------------------------------------------------- coercions (Excel semantics)


def _num(v: Value) -> float:
    t = type(v)
    if t is float:
        return v  # type: ignore[return-value]
    if v is None:
        return 0.0
    if t is bool:
        return 1.0 if v else 0.0
    if t is int:
        return float(v)  # type: ignore[arg-type]
    if t is XLError:
        raise XLRaise(v)  # type: ignore[arg-type]
    if t is str:
        s = v.strip()  # type: ignore[union-attr]
        try:
            return float(s.rstrip("%")) / 100.0 if s.endswith("%") else float(s)
        except ValueError:
            raise XLRaise(VALUE) from None
    raise XLRaise(VALUE)


def _text(v: Value) -> str:
    if v is None:
        return ""
    t = type(v)
    if t is str:
        return v  # type: ignore[return-value]
    if t is bool:
        return "TRUE" if v else "FALSE"
    if t is XLError:
        raise XLRaise(v)  # type: ignore[arg-type]
    f = float(v)  # type: ignore[arg-type]
    if f.is_integer() and abs(f) < 1e15:
        return str(int(f))
    return repr(f) if abs(f) >= 1e-4 else f"{f:.15G}"


def _truth(v: Value) -> bool:
    t = type(v)
    if t is bool:
        return v  # type: ignore[return-value]
    if t is float or t is int:
        return v != 0
    if v is None:
        return False
    if t is XLError:
        raise XLRaise(v)  # type: ignore[arg-type]
    s = str(v).upper()
    if s == "TRUE":
        return True
    if s == "FALSE":
        return False
    raise XLRaise(VALUE)


def _cmp_key(v: Value) -> tuple[int, float | str | bool]:
    """Excel ordering: numbers < text < logicals; text compares case-insensitively."""
    t = type(v)
    if t is float or t is int:
        return 0, float(v)  # type: ignore[arg-type]
    if t is str:
        return 1, v.lower()  # type: ignore[union-attr]
    if t is bool:
        return 2, v  # type: ignore[return-value]
    if t is XLError:
        raise XLRaise(v)  # type: ignore[arg-type]
    return 0, 0.0


def _compare(op: str, a: Value, b: Value) -> bool:
    # Blank compares as 0 against numbers, "" against text, FALSE against logicals.
    if a is None:
        a = "" if isinstance(b, str) else (False if isinstance(b, bool) else 0.0)
    if b is None:
        b = "" if isinstance(a, str) else (False if isinstance(a, bool) else 0.0)
    ka, kb = _cmp_key(a), _cmp_key(b)
    if op == "=":
        return ka == kb
    if op == "<>":
        return ka != kb
    if op == "<":
        return ka < kb
    if op == ">":
        return ka > kb
    if op == "<=":
        return ka <= kb
    return ka >= kb


def _finite(x: float) -> float:
    if math.isfinite(x):
        return x
    raise XLRaise(NUM_ERR)


def _round_half_away(x: float, digits: int) -> float:
    m = 10.0 ** digits
    return math.copysign(math.floor(abs(x) * m + 0.5 + 1e-9) / m, x)


# --------------------------------------------------------------------------- compiler


def _compile_scalar(node: Node) -> Fn:
    if isinstance(node, Num):
        v = node.value
        return lambda V: v
    if isinstance(node, Str):
        s = node.value
        return lambda V: s
    if isinstance(node, Bool):
        b = node.value
        return lambda V: b
    if isinstance(node, Err):
        err = XLError(node.code)

        def raise_err(V):
            raise XLRaise(err)

        return raise_err
    if isinstance(node, MissingArg):
        return lambda V: None
    if isinstance(node, CellRef):
        ref = node.ref
        return lambda V: V.get(ref)
    if isinstance(node, RangeRef):
        raise Unsupported(f"range {node.text} used as a single value (implicit intersection)")
    if isinstance(node, Unary):
        f = _compile_scalar(node.operand)
        if node.op == "-":
            return lambda V: -_num(f(V))
        return lambda V: _num(f(V))
    if isinstance(node, Postfix):
        f = _compile_scalar(node.operand)
        return lambda V: _num(f(V)) / 100.0
    if isinstance(node, Binary):
        return _compile_binary(node)
    if isinstance(node, Call):
        return _compile_call(node)
    raise Unsupported(f"cannot compile {type(node).__name__}")


def _compile_binary(node: Binary) -> Fn:
    a, b, op = _compile_scalar(node.left), _compile_scalar(node.right), node.op
    if op == "+":
        return lambda V: _num(a(V)) + _num(b(V))
    if op == "-":
        return lambda V: _num(a(V)) - _num(b(V))
    if op == "*":
        return lambda V: _num(a(V)) * _num(b(V))
    if op == "/":
        def div(V):
            x, y = _num(a(V)), _num(b(V))
            if y == 0:
                raise XLRaise(DIV0)
            return x / y

        return div
    if op == "^":
        def power(V):
            x, y = _num(a(V)), _num(b(V))
            try:
                r = x ** y
            except (OverflowError, ZeroDivisionError):
                raise XLRaise(NUM_ERR if x != 0 else DIV0) from None
            if isinstance(r, complex):
                raise XLRaise(NUM_ERR)
            return _finite(r)

        return power
    if op == "&":
        return lambda V: _text(a(V)) + _text(b(V))
    if op in ("=", "<>", "<", ">", "<=", ">="):
        return lambda V: _compare(op, a(V), b(V))
    raise Unsupported(f"operator {op}")


def _arg_values(nodes: tuple[Node, ...]) -> Callable[[Mapping[str, Value]], list[tuple[Value, bool]]]:
    """Compile aggregate arguments: each yields (value, came_from_range)."""
    parts: list[tuple[bool, object]] = []
    for n in nodes:
        if isinstance(n, RangeRef):
            parts.append((True, tuple(n.cells())))
        else:
            parts.append((False, _compile_scalar(n)))

    def values(V):
        out = []
        for is_range, p in parts:
            if is_range:
                for ref in p:  # type: ignore[union-attr]
                    out.append((V.get(ref), True))
            else:
                out.append((p(V), False))  # type: ignore[operator]
        return out

    return values


def _numbers(pairs: list[tuple[Value, bool]]) -> list[float]:
    """SUM-family semantics: ranges skip text/logicals/blanks; direct args are coerced."""
    out = []
    for v, from_range in pairs:
        t = type(v)
        if t is XLError:
            raise XLRaise(v)  # type: ignore[arg-type]
        if from_range:
            if t is float or t is int:
                out.append(float(v))  # type: ignore[arg-type]
        elif v is not None:
            out.append(_num(v))
    return out


def _compile_call(node: Call) -> Fn:
    name, args = node.name, node.args
    n = len(args)

    def need(lo: int, hi: int | None = None) -> None:
        if n < lo or (hi is not None and n > hi):
            raise Unsupported(f"{name} with {n} arguments")

    if name in ("SUM", "MIN", "MAX", "AVERAGE", "PRODUCT", "COUNT", "COUNTA"):
        need(1)
        vals = _arg_values(args)
        if name == "SUM":
            return lambda V: math.fsum(_numbers(vals(V)))
        if name == "MIN":
            return lambda V: min(_numbers(vals(V)), default=0.0)
        if name == "MAX":
            return lambda V: max(_numbers(vals(V)), default=0.0)
        if name == "PRODUCT":
            return lambda V: (lambda xs: math.prod(xs) if xs else 0.0)(_numbers(vals(V)))

        if name == "AVERAGE":
            def average(V):
                xs = _numbers(vals(V))
                if not xs:
                    raise XLRaise(DIV0)
                return math.fsum(xs) / len(xs)

            return average
        if name == "COUNT":
            return lambda V: float(sum(1 for v, _ in vals(V) if type(v) in (float, int)))
        return lambda V: float(sum(1 for v, _ in vals(V) if v is not None))

    if name == "IF":
        need(1, 3)
        cond = _compile_scalar(args[0])
        yes = _compile_scalar(args[1]) if n > 1 else (lambda V: True)
        no = _compile_scalar(args[2]) if n > 2 else (lambda V: False)
        yes_missing = n > 1 and args[1] is MISSING
        no_missing = n > 2 and args[2] is MISSING

        def if_(V):
            if _truth(cond(V)):
                return 0.0 if yes_missing else yes(V)
            return 0.0 if no_missing else no(V)

        return if_

    if name == "IFERROR":
        need(2, 2)
        val, alt = _compile_scalar(args[0]), _compile_scalar(args[1])

        def iferror(V):
            try:
                v = val(V)
            except XLRaise:
                return alt(V)
            except ZeroDivisionError:
                return alt(V)
            return alt(V) if type(v) is XLError else v

        return iferror

    if name in ("AND", "OR"):
        need(1)
        vals = _arg_values(args)

        def logical(V):
            bools = []
            for v, from_range in vals(V):
                if type(v) is XLError:
                    raise XLRaise(v)
                if from_range and (v is None or isinstance(v, str)):
                    continue
                bools.append(_truth(v))
            if not bools:
                raise XLRaise(VALUE)
            return all(bools) if name == "AND" else any(bools)

        return logical

    if name == "NOT":
        need(1, 1)
        f = _compile_scalar(args[0])
        return lambda V: not _truth(f(V))

    if name in ("ROUND", "ROUNDUP", "ROUNDDOWN"):
        need(2, 2)
        x, d = _compile_scalar(args[0]), _compile_scalar(args[1])

        def rounding(V):
            v, digits = _num(x(V)), int(_num(d(V)))
            m = 10.0 ** digits
            if name == "ROUND":
                return _round_half_away(v, digits)
            if name == "ROUNDUP":
                return math.copysign(math.ceil(abs(v) * m - 1e-9) / m, v)
            return math.copysign(math.floor(abs(v) * m + 1e-9) / m, v)

        return rounding

    if name in ("ABS", "INT", "SQRT", "SIGN", "EXP", "LN"):
        need(1, 1)
        f = _compile_scalar(args[0])

        def unary_math(V):
            v = _num(f(V))
            if name == "ABS":
                return abs(v)
            if name == "INT":
                return float(math.floor(v))
            if name == "SIGN":
                return float((v > 0) - (v < 0))
            if name == "SQRT":
                if v < 0:
                    raise XLRaise(NUM_ERR)
                return math.sqrt(v)
            if name == "EXP":
                return _finite(math.exp(v)) if v < 709 else _finite(math.inf)
            if v <= 0:
                raise XLRaise(NUM_ERR)
            return math.log(v)

        return unary_math

    if name in ("MOD", "POWER"):
        need(2, 2)
        a, b = _compile_scalar(args[0]), _compile_scalar(args[1])
        if name == "POWER":
            return _compile_binary(Binary("^", args[0], args[1]))

        def mod(V):
            x, y = _num(a(V)), _num(b(V))
            if y == 0:
                raise XLRaise(DIV0)
            return x - y * math.floor(x / y)

        return mod

    if name == "SUMPRODUCT":
        need(1)
        if not all(isinstance(a, RangeRef) for a in args):
            raise Unsupported("SUMPRODUCT with non-range arguments")
        shapes = {a.shape for a in args}  # type: ignore[union-attr]
        if len(shapes) != 1:
            raise Unsupported("SUMPRODUCT with ranges of different shapes")
        ranges = [tuple(a.cells()) for a in args]  # type: ignore[union-attr]

        def sumproduct(V):
            total = 0.0
            for cells in zip(*ranges):
                prod = 1.0
                for ref in cells:
                    v = V.get(ref)
                    if type(v) is XLError:
                        raise XLRaise(v)
                    prod *= float(v) if type(v) in (float, int) else 0.0
                total += prod
            return total

        return sumproduct

    if name in ("ISERROR", "ISBLANK", "ISNUMBER", "ISTEXT"):
        need(1, 1)
        f = _compile_scalar(args[0])

        def is_(V):
            try:
                v = f(V)
            except XLRaise:
                return name == "ISERROR"
            if name == "ISERROR":
                return type(v) is XLError
            if name == "ISBLANK":
                return v is None
            if name == "ISNUMBER":
                return type(v) in (float, int)
            return type(v) is str

        return is_

    raise Unsupported(f"function {name} is not in the compiled subset")


# --------------------------------------------------------------------------- engines


class EngineBase:
    name = "base"
    baseline: dict[str, Value]
    recalcs: int

    def run(self, perturbation: Mapping[str, Value], outputs: Iterable[str] | None = None) -> Mapping[str, Value]:
        """One real recalculation. Values are guaranteed correct for ``outputs`` (all cells if None)."""
        raise NotImplementedError


def as_float(v: Value) -> float | None:
    """Numeric view of a cell value for rules and deltas (None for text/errors/blank-as-None)."""
    if type(v) is float or type(v) is int:
        return float(v)  # type: ignore[arg-type]
    if type(v) is bool:
        return 1.0 if v else 0.0
    return None


class CompiledEngine(EngineBase):
    name = "abattoir-compiled"

    def __init__(self, book: WorkbookData, graph: DependencyGraph):
        self.graph = graph
        self.code: dict[str, Fn] = {}
        problems: list[str] = []
        for ref in graph.order:
            try:
                self.code[ref] = _compile_scalar(graph.asts[ref])
            except Unsupported as e:
                problems.append(f"{ref}: {e}")
        if problems:
            raise Unsupported("; ".join(problems[:5]) + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""))
        self.order = graph.order
        self.position = graph.position
        self.baseline: dict[str, Value] = dict(book.constants)
        self._evaluate(self.baseline, self.order)
        self.recalcs = 0
        self._affected_cache: dict[frozenset[str], list[str]] = {}
        self._needed_cache: dict[frozenset[str], frozenset[str]] = {}

    def _eval(self, ref: str, V: Mapping[str, Value]) -> Value:
        try:
            v = self.code[ref](V)
        except XLRaise as e:
            return e.err
        except ZeroDivisionError:
            return DIV0
        except (OverflowError, ValueError):
            return NUM_ERR
        if v is None:
            return 0.0  # a formula pointing at a blank cell shows 0
        if type(v) is float and not math.isfinite(v):
            return NUM_ERR
        return v

    def _evaluate(self, V: dict[str, Value], refs: Iterable[str]) -> None:
        for ref in refs:
            V[ref] = self._eval(ref, V)

    def _affected(self, inputs: frozenset[str]) -> list[str]:
        if inputs not in self._affected_cache:
            cells: set[str] = set()
            for ref in inputs:
                cells |= self.graph.descendants(ref)
            cells -= inputs  # an overridden formula cell keeps its forced value
            self._affected_cache[inputs] = sorted((c for c in cells if c in self.code), key=self.position.__getitem__)
        return self._affected_cache[inputs]

    def _needed(self, outputs: frozenset[str]) -> frozenset[str]:
        if outputs not in self._needed_cache:
            needed: set[str] = set(outputs)
            for ref in outputs:
                needed |= self.graph.ancestors(ref)
            self._needed_cache[outputs] = frozenset(needed)
        return self._needed_cache[outputs]

    def run(self, perturbation: Mapping[str, Value], outputs: Iterable[str] | None = None) -> dict[str, Value]:
        V = dict(self.baseline)
        V.update(perturbation)
        affected = self._affected(frozenset(perturbation))
        if outputs is not None:
            needed = self._needed(frozenset(outputs))
            affected = [r for r in affected if r in needed]
        self._evaluate(V, affected)
        self.recalcs += 1
        return V


def write_clean_copy(book: WorkbookData, dest: Path) -> Path:
    """Write the workbook's values, formulas and defined names (nothing else) to ``dest``."""
    from openpyxl import Workbook
    from openpyxl.workbook.defined_name import DefinedName

    wb = Workbook()
    wb.remove(wb.active)
    sheets = {name: wb.create_sheet(name) for name in book.sheets}
    for ref, value in book.constants.items():
        sheet, cell = ref.rsplit("!", 1)
        c = sheets[sheet][cell]
        c.value = value
        if isinstance(value, str):
            c.data_type = "e" if value in _ERROR_CODES else "s"
    for ref, formula in book.formulas.items():
        sheet, cell = ref.rsplit("!", 1)
        sheets[sheet][cell].value = formula
    for name, scopes in book.names.items():
        for scope, target in scopes.items():
            if not target:
                continue
            if scope is None:
                wb.defined_names[name] = DefinedName(name, attr_text=target)
            elif scope in sheets:
                sheets[scope].defined_names[name] = DefinedName(name, attr_text=target)
    wb.save(dest)
    return dest


_ERROR_CODES = {"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A"}


class FormulasEngine(EngineBase):
    """The `formulas` library behind the same interface: reference oracle and slow-path fallback."""

    name = "formulas"

    def __init__(self, book: WorkbookData):
        from abattoir.formulas_compat import formulas

        # The library reads files, and walks every coordinate of each sheet's bounding box. It gets a
        # clean copy holding only values, formulas and names, so formatting that reaches the edge of a
        # sheet costs nothing and the box is the used range that ingest already bounded.
        with tempfile.TemporaryDirectory() as tmp:
            copy = write_clean_copy(book, Path(tmp) / book.path.name)
            self.xl = formulas.ExcelModel().loads(str(copy)).finish()
        solution = self.xl.calculate()
        self.keys: dict[str, str] = {}
        for k in solution:
            sheet_part, cell = k.rsplit("!", 1)
            if ":" in cell:
                continue
            sheet = sheet_part.strip("'").split("]", 1)[-1]
            self.keys[f"{sheet.upper()}!{cell.upper()}"] = k
        self._canon = {s.upper(): s for s in book.sheets}
        self.baseline: dict[str, Value] = dict(book.constants)
        for upper_ref, key in self.keys.items():
            sheet, cell = upper_ref.rsplit("!", 1)
            if sheet in self._canon:
                self.baseline[f"{self._canon[sheet]}!{cell}"] = self._convert(solution[key])
        self.recalcs = 0

    def key(self, ref: str) -> str | None:
        sheet, cell = ref.rsplit("!", 1)
        return self.keys.get(f"{sheet.upper()}!{cell.upper()}")

    @staticmethod
    def _convert(v) -> Value:
        val = getattr(v, "value", v)
        if not isinstance(val, str):  # unwrap 1x1 arrays; never index into a string
            try:
                val = val[0][0]
            except (TypeError, IndexError, KeyError):
                pass
        if hasattr(val, "item") and not isinstance(val, str):
            val = val.item()
        from formulas.tokens.operand import XlError

        if isinstance(val, XlError):  # a str subclass: test before str
            return XLError(str(val))
        if isinstance(val, bool) or val is None:
            return val
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str):
            return val
        text = str(val)
        if text.startswith("#"):
            return XLError(text)
        return text

    def run(self, perturbation: Mapping[str, Value], outputs: Iterable[str] | None = None) -> dict[str, Value]:
        inputs = {}
        for ref, v in perturbation.items():
            k = self.key(ref)
            if k is None:  # D-005: never let formulas silently ignore an input
                raise KeyError(f"formulas has no cell {ref}")
            inputs[k] = v
        out_refs = list(outputs) if outputs is not None else None
        out_keys = [k for r in out_refs if (k := self.key(r))] if out_refs is not None else None
        sol = self.xl.calculate(inputs=inputs, outputs=out_keys) if out_keys else self.xl.calculate(inputs=inputs)
        V = dict(self.baseline)
        V.update(perturbation)
        for upper_ref, key in self.keys.items():
            if key in sol:
                sheet, cell = upper_ref.rsplit("!", 1)
                if sheet in self._canon:
                    V[f"{self._canon[sheet]}!{cell}"] = self._convert(sol[key])
        self.recalcs += 1
        return V


# --------------------------------------------------------------------------- selection + oracle


def values_match(a: Value, b: Value, rel: float = 1e-9) -> bool:
    fa, fb = as_float(a), as_float(b)
    if fa is not None and fb is not None:
        return abs(fa - fb) <= max(rel * max(abs(fa), abs(fb)), 1e-9)
    if isinstance(a, XLError) or isinstance(b, XLError):
        return isinstance(a, XLError) and isinstance(b, XLError)
    if a in (None, "") and b in (None, "", 0.0):
        return True
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    return a == b


@dataclass
class EngineSelection:
    engine: EngineBase
    warnings: list[str]
    oracle_checked: int  # formula cells compared against `formulas`
    seconds: float


def select_engine(book: WorkbookData, graph: DependencyGraph, verify: bool = True) -> EngineSelection:
    """Compiled engine when it agrees with `formulas` on every formula cell; otherwise `formulas` itself."""
    t0 = time.perf_counter()
    warnings: list[str] = []
    compiled: CompiledEngine | None = None
    try:
        compiled = CompiledEngine(book, graph)
    except Unsupported as e:
        warnings.append(f"compiled engine unavailable ({e}); using the formulas library (slower)")

    oracle: FormulasEngine | None = None
    if verify or compiled is None:
        try:
            oracle = FormulasEngine(book)
        except Exception as e:  # noqa: BLE001 - formulas raises many types on exotic files
            if compiled is None:
                from abattoir.ingest import UnsupportedWorkbook

                raise UnsupportedWorkbook([f"no engine could compile the workbook: {type(e).__name__}: {e}"]) from e
            warnings.append(f"reference check skipped: formulas could not load the workbook ({type(e).__name__})")

    checked = 0
    if compiled is not None and oracle is not None:
        mismatches = []
        for ref in graph.order:
            if ref not in oracle.baseline:
                continue
            checked += 1
            if not values_match(compiled.baseline.get(ref), oracle.baseline[ref]):
                mismatches.append(f"{ref} compiled={compiled.baseline.get(ref)!r} formulas={oracle.baseline[ref]!r}")
        if mismatches:
            warnings.append(f"compiled engine disagreed with formulas on {len(mismatches)} cells "
                            f"(e.g. {mismatches[0]}); using the formulas library (slower)")
            compiled = None

    engine: EngineBase = compiled if compiled is not None else oracle  # type: ignore[assignment]

    if book.has_cached_values:
        diffs = [r for r in graph.order if book.cached.get(r) is not None
                 and not values_match(engine.baseline.get(r), book.cached[r], rel=1e-6)]
        if diffs:
            warnings.append(f"{len(diffs)} formula cells differ from the values cached in the file "
                            f"(e.g. {diffs[0]}); the audit uses recalculated values")
    return EngineSelection(engine=engine, warnings=warnings, oracle_checked=checked,
                           seconds=time.perf_counter() - t0)
