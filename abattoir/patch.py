"""Apply proposed fixes to an in-memory copy of a workbook and recalculate it (stages 7 and 8).

A fix is a set of edits: cell -> new formula ("=...") or new constant. The copy gets its own
dependency graph and engine, so pricing a fix never touches the audited model's engine.
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path
from typing import Mapping

from abattoir.engine import CompiledEngine, EngineBase, FormulasEngine, Value
from abattoir.graph import build_graph
from abattoir.ingest import WorkbookData

Edits = Mapping[str, "str | float"]


def apply_edits(book: WorkbookData, edits: Edits) -> WorkbookData:
    """A copy of ``book`` with ``edits`` applied. The original is never modified."""
    constants: dict[str, Value] = dict(book.constants)
    formulas = dict(book.formulas)
    for ref, new in edits.items():
        if isinstance(new, str) and new.startswith("="):
            constants.pop(ref, None)
            formulas[ref] = new
        else:
            formulas.pop(ref, None)
            constants[ref] = float(new) if isinstance(new, (int, float)) and not isinstance(new, bool) else new
    return dataclasses.replace(book, constants=constants, formulas=formulas, cached={}, warnings=[])


def write_edits(src: Path, edits: Edits, dest: Path) -> Path:
    """Write ``edits`` into a copy of the file at ``src`` with openpyxl (styles kept)."""
    from openpyxl import load_workbook

    wb = load_workbook(src)
    for ref, new in edits.items():
        sheet, cell = ref.rsplit("!", 1)
        wb[sheet][cell].value = new
    wb.calculation.fullCalcOnLoad = True  # openpyxl stores no recalculated values (§8.8)
    wb.save(dest)
    return dest


def patched_engine(book: WorkbookData, edits: Edits, like: EngineBase) -> EngineBase:
    """An engine of the same kind as ``like`` over the edited copy."""
    patched = apply_edits(book, edits)
    if isinstance(like, CompiledEngine):
        return CompiledEngine(patched, build_graph(patched))
    with tempfile.TemporaryDirectory() as tmp:  # the formulas library reads files, not dicts
        path = write_edits(book.path, edits, Path(tmp) / book.path.name)
        return FormulasEngine(dataclasses.replace(patched, path=path))
