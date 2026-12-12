"""Data retention: uploaded models, corrected copies and cached Gemini answers expire (audit M-7, S-7).

Uploaded financial models are confidential. Nothing here is a backup: an audit older than the retention
period is deleted with its upload, report and corrected files, and the Gemini cache is kept under a size cap.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

log = logging.getLogger("abattoir.retention")

AUDIT_FILES = ("status.json", "report.json", "meta.json", "events.jsonl")


def _last_touched(d: Path) -> float:
    times = [d.stat().st_mtime]
    for name in AUDIT_FILES:
        p = d / name
        if p.exists():
            times.append(p.stat().st_mtime)
    return max(times)


def sweep_audits(root: Path, max_age_s: float, keep: set[str] = frozenset(), now: float | None = None) -> list[str]:
    """Delete audit folders not touched for ``max_age_s``; ``keep`` (running audits) are never deleted."""
    now = time.time() if now is None else now
    removed: list[str] = []
    if max_age_s <= 0 or not root.is_dir():
        return removed
    for d in root.iterdir():
        if not d.is_dir() or d.name in keep or d.name.startswith("."):
            continue
        try:
            if now - _last_touched(d) > max_age_s:
                shutil.rmtree(d, ignore_errors=True)
                removed.append(d.name)
        except OSError:  # removed concurrently, or unreadable: try again next sweep
            continue
    return removed


def sweep_cache(cache_dir: Path, max_age_s: float, max_bytes: int, now: float | None = None) -> int:
    """Delete cached answers older than ``max_age_s``, stray temp files, then the oldest until under ``max_bytes``."""
    now = time.time() if now is None else now
    if not cache_dir.is_dir():
        return 0
    removed = 0
    entries: list[tuple[float, int, Path]] = []
    for p in cache_dir.iterdir():
        try:
            st = p.stat()
        except OSError:
            continue
        stale_tmp = p.suffix == ".tmp" and now - st.st_mtime > 3600
        expired = max_age_s > 0 and now - st.st_mtime > max_age_s
        if p.is_file() and (stale_tmp or (p.suffix == ".json" and expired)):
            p.unlink(missing_ok=True)
            removed += 1
        elif p.is_file() and p.suffix == ".json":
            entries.append((st.st_mtime, st.st_size, p))
    total = sum(size for _, size, _ in entries)
    if max_bytes > 0 and total > max_bytes:
        for _, size, p in sorted(entries):
            p.unlink(missing_ok=True)
            removed += 1
            total -= size
            if total <= max_bytes:
                break
    return removed
