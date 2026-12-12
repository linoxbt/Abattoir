"""Stage 2 — dependency graph (spec §7.2).

Every formula is parsed once (``abattoir.formula``); the resulting ASTs are kept
here and reused by the compiled engine. Edges run precedent -> dependent and
carry the original range text, so the range-completeness rule (I8) can read
exactly what the author wrote.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

import networkx as nx

from abattoir.formula import CellRef, FormulaError, Node, RangeRef, parse, references
from abattoir.ingest import UnsupportedWorkbook, WorkbookData
from abattoir.refs import coords


@dataclass
class DependencyGraph:
    g: nx.DiGraph
    asts: dict[str, Node]
    order: list[str]  # formula cells in topological order
    reads: dict[str, list[CellRef | RangeRef]] = field(default_factory=dict)  # formula -> refs as written

    def __post_init__(self) -> None:
        self.position = {ref: i for i, ref in enumerate(self.order)}
        self._desc_cache: dict[str, frozenset[str]] = {}
        self._anc_cache: dict[str, frozenset[str]] = {}

    # --------------------------------------------------------------- traversal
    def precedents(self, ref: str) -> list[str]:
        return list(self.g.predecessors(ref)) if ref in self.g else []

    def dependents(self, ref: str) -> list[str]:
        return list(self.g.successors(ref)) if ref in self.g else []

    def descendants(self, ref: str) -> frozenset[str]:
        if ref not in self._desc_cache:
            self._desc_cache[ref] = frozenset(nx.descendants(self.g, ref)) if ref in self.g else frozenset()
        return self._desc_cache[ref]

    def ancestors(self, ref: str) -> frozenset[str]:
        if ref not in self._anc_cache:
            self._anc_cache[ref] = frozenset(nx.ancestors(self.g, ref)) if ref in self.g else frozenset()
        return self._anc_cache[ref]

    def is_formula(self, ref: str) -> bool:
        return ref in self.asts

    def ranges_read(self, ref: str) -> list[RangeRef]:
        return [r for r in self.reads.get(ref, []) if isinstance(r, RangeRef)]

    def shortest_path(self, source: str, target: str) -> list[str] | None:
        try:
            return nx.shortest_path(self.g, source, target)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None


# Sum of the areas of every range every formula reads. Each range cell is visited when the graph is built
# and again on every recalculation, so this bounds both. A 200-row, 40-column model summing whole blocks
# stays far below it; 300 formulas each summing a 65,536-row column did not (S-1).
MAX_RANGE_CELLS = 1_500_000


def build_graph(book: WorkbookData) -> DependencyGraph:
    ctx = book.parse_context()
    g = nx.DiGraph()
    asts: dict[str, Node] = {}
    reads: dict[str, list[CellRef | RangeRef]] = {}
    errors: list[str] = []
    existing = set(book.constants) | set(book.formulas)
    range_cells = 0

    for ref in book.constants:
        g.add_node(ref)
    for ref, text in book.formulas.items():
        sheet = coords(ref)[0]
        g.add_node(ref)
        try:
            ast = parse(text, sheet, ctx)
        except FormulaError as e:
            errors.append(f"{ref}: {e}")
            continue
        asts[ref] = ast
        refs = list(references(ast))
        reads[ref] = refs
        for r in refs:
            if isinstance(r, RangeRef):
                range_cells += (r.r2 - r.r1 + 1) * (r.c2 - r.c1 + 1)
                if range_cells > MAX_RANGE_CELLS:
                    raise UnsupportedWorkbook([
                        f"the formulas read more than {MAX_RANGE_CELLS:,} cells through ranges in total "
                        f"(reached at {ref}: {r.text}); split the model or narrow its ranges"])
            cells = [r.ref] if isinstance(r, CellRef) else r.cells()
            for cell in cells:
                if cell not in existing:
                    continue  # blank cells carry no value; nothing to trace
                if g.has_edge(cell, ref):
                    g[cell][ref]["ranges"].append(r.text)
                else:
                    g.add_edge(cell, ref, ranges=[r.text])

    if errors:
        more = f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""
        raise UnsupportedWorkbook([f"unsupported formula syntax: {e}" for e in errors[:5]] + ([more] if more else []))

    if not nx.is_directed_acyclic_graph(g):
        cycle = nx.find_cycle(g)
        path = " -> ".join([u for u, _ in cycle] + [cycle[0][0]])
        raise UnsupportedWorkbook([f"circular reference: {path}"])

    order = [n for n in nx.lexicographical_topological_sort(g, key=_sort_key) if n in asts]
    return DependencyGraph(g=g, asts=asts, order=order, reads=reads)


@lru_cache(maxsize=65536)
def _sort_key(ref: str) -> tuple[str, int, int]:
    """Deterministic tie-break for the topological order (same file -> same order)."""
    return coords(ref)
