"""Job state machine and event bus shared by the REST API and the MCP tools (spec §10, §11, §13).

An audit runs in a worker thread. Every event the pipeline emits is appended to the job's log with a
sequence number and the seconds since the job started, so a client that connects late (or reconnects
with Last-Event-ID) replays exactly what happened: nothing is synthesized for the UI.

Each audit has a directory under ``<data_dir>/audits/<id>/`` holding the uploaded file, ``meta.json``,
``report.json`` and the corrected workbooks. A job that is no longer in memory (after a restart) is
reloaded from that directory; cell explanations then rebuild the graph from the stored file.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from abattoir.audit import AuditOutcome, run_audit
from abattoir.config import Settings, get_settings
from abattoir.engine import FormulasEngine, as_float, select_engine
from abattoir.fixer import corrected_name, is_corrected_name, write_corrected
from abattoir.graph import DependencyGraph, build_graph
from abattoir.ingest import UnsupportedWorkbook, WorkbookData, load_workbook
from abattoir.layout import Layout, detect_layout
from abattoir.limits import SlidingWindow
from abattoir.models import (
    AuditReport,
    AuditSummary,
    CellExplanation,
    CellNeighbour,
    FindingSummary,
    FixResult,
    LinkedCell,
)
from abattoir.retention import sweep_audits, sweep_cache
from abattoir.refs import coords, make, parse_cell, row_id, sort_key, split

log = logging.getLogger("abattoir.audits")
AUDIT_ID = re.compile(r"^[0-9a-f]{12}$")
SOURCE_NAME = "source.xlsx"
MAX_SUBSET_FILES = 16
TERMINAL = ("done", "failed")
DEMO_DIR = Path(__file__).resolve().parent.parent / "demo"
DEMO_FILES = {"buggy": "helio_model.xlsx", "clean": "helio_model_clean.xlsx"}
NEIGHBOURS = 3  # period columns on each side of a cell in explain_cell's mini-grid
MAX_LINKS = 40  # precedents / dependents listed per cell


class Busy(Exception):
    """Too many audits queued or running, or a rate limit was hit (HTTP 429 with Retry-After)."""

    def __init__(self, message: str, retry_after: float = 5.0):
        super().__init__(message)
        self.retry_after = retry_after


class NotFound(Exception):
    pass


class InvalidRequest(Exception):
    pass


def demo_path(variant: str) -> Path:
    if variant not in DEMO_FILES:
        raise InvalidRequest(f"unknown demo variant {variant!r}; use 'buggy' or 'clean'")
    return DEMO_DIR / DEMO_FILES[variant]


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        log.warning("could not write %s: %s", path, e)
        tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_status(job: "Job") -> None:
    _write_atomic(job.dir / "status.json", json.dumps({"status": job.status, "file_name": job.file_name,
                                                        "error": job.error}))


def _save_events(job: "Job") -> None:
    events = job.events_after(0)
    _write_atomic(job.dir / "events.jsonl",
                  "".join(json.dumps({"event": e.event, "data": e.data}, default=str) + "\n" for e in events))


def _read_events(d: Path) -> list[dict]:
    try:
        lines = (d / "events.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and isinstance(e.get("event"), str) and isinstance(e.get("data"), dict):
            out.append(e)
    return out


def audits_root(settings: Settings) -> Path:
    """The first writable audits directory: the configured data dir, else ./data in the repo."""
    for base in (settings.data_dir, Path(__file__).resolve().parent.parent / "data"):
        root = base / "audits"
        try:
            root.mkdir(parents=True, exist_ok=True)
            probe = root / f".write-test-{uuid.uuid4().hex}"  # unique: concurrent probes must not collide
            probe.touch()
            probe.unlink()
            return root
        except OSError:
            continue
    raise OSError("no writable data directory")


def _mtime(p: Path) -> float:
    """A file's modification time; 0 when it has just been removed (retention may run at the same time)."""
    try:
        return p.stat().st_mtime
    except FileNotFoundError:
        return 0.0


@dataclass
class Event:
    seq: int
    event: str
    data: dict[str, Any]


@dataclass
class Job:
    id: str
    file_name: str
    dir: Path
    seed: int | None = None
    max_experiments: int | None = None
    status: str = "queued"
    stage: str | None = None
    error: dict[str, Any] | None = None
    report: AuditReport | None = None
    outcome: AuditOutcome | None = None
    events: list[Event] = field(default_factory=list)
    started: float = field(default_factory=time.perf_counter)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    # Serialises writing and pruning this audit's corrected-file subsets (second review M5).
    files_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    finished: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def source(self) -> Path:
        return self.dir / SOURCE_NAME

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL

    def emit(self, event: str, data: dict[str, Any]) -> None:
        payload = dict(data)
        payload.setdefault("t", round(time.perf_counter() - self.started, 3))
        with self._lock:
            if event == "stage" and data.get("status") == "started":
                self.stage = data.get("stage")
            self.events.append(Event(len(self.events) + 1, event, payload))

    def events_after(self, seq: int) -> list[Event]:
        with self._lock:
            return self.events[seq:]

    def snapshot(self) -> dict[str, Any]:
        return {"audit_id": self.id, "file_name": self.file_name, "status": self.status, "stage": self.stage,
                "report": self.report.model_dump(mode="json") if self.report else None, "error": self.error}


@dataclass
class CellContext:
    book: WorkbookData
    graph: DependencyGraph
    layout: Layout
    baseline: dict[str, Any]


KEEP_STATES = 4  # finished audits whose full pipeline state stays in memory


class AuditManager:
    """Runs audits in a bounded thread pool and keeps recent jobs (and their pipeline state) in memory."""

    def __init__(self, settings: Settings | None = None, *, max_running: int = 2, max_queued: int = 4,
                 keep: int = 32, use_llm: bool = True):
        self.settings = settings or get_settings()
        self.max_running = max_running
        self.max_queued = max_queued
        self.keep = keep
        self.use_llm = use_llm
        self._pool = ThreadPoolExecutor(max_workers=max_running, thread_name_prefix="audit")
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._contexts: OrderedDict[str, CellContext] = OrderedDict()
        self._lock = threading.Lock()
        self._root: Path | None = None
        self._reserved = 0  # slots held by submissions still validating or downloading
        self._per_client = SlidingWindow(self.settings.audits_per_ip, 600)
        self._global = SlidingWindow(self.settings.audits_per_hour, 3600)
        self._last_sweep = 0.0

    # ------------------------------------------------------------------ retention

    SWEEP_EVERY_S = 600.0

    def sweep(self, force: bool = False) -> list[str]:
        """Delete expired audits and trim the Gemini cache (audit M-7, S-7). Cheap to call often."""
        now = time.time()
        with self._lock:
            if not force and now - self._last_sweep < self.SWEEP_EVERY_S:
                return []
            self._last_sweep = now
            running = {k for k, j in self._jobs.items() if not j.terminal}
        max_age = self.settings.retention_hours * 3600
        removed = sweep_audits(self.root, max_age, keep=running, now=now)
        with self._lock:
            for k in removed:
                self._jobs.pop(k, None)
                self._contexts.pop(k, None)
        try:
            from abattoir.llm import _cache_dir

            sweep_cache(_cache_dir(self.settings), max_age, self.settings.llm_cache_max_mb * 1_000_000, now=now)
        except OSError:
            pass
        if removed:
            log.info("retention: removed %d expired audits", len(removed))
        return removed

    # ------------------------------------------------------------------ submission

    @property
    def root(self) -> Path:
        with self._lock:
            if self._root is None:
                self._root = audits_root(self.settings)
            return self._root

    def new_dir(self) -> tuple[str, Path]:
        audit_id = uuid.uuid4().hex[:12]
        d = self.root / audit_id
        d.mkdir(parents=True, exist_ok=False)
        return audit_id, d

    def active(self) -> int:
        with self._lock:
            return self._active_locked()

    def _active_locked(self) -> int:
        return sum(1 for j in self._jobs.values() if not j.terminal)

    @property
    def capacity(self) -> int:
        return self.max_running + self.max_queued

    def check_capacity(self) -> None:
        """Cheap early refusal (before reading a large body). ``slot()`` is the binding check."""
        with self._lock:
            busy = self._active_locked() + self._reserved
        if busy >= self.capacity:
            raise Busy(f"{busy} audits are queued or running; try again shortly")

    def admit(self, client: str) -> None:
        """Per-client audit rate limit, plus a look at the global one (audit S-2). Raises Busy with a hint.

        Call it once the request is well formed, so junk (wrong content type, bad JSON) costs nothing.
        The global hourly budget is only spent when an audit is actually queued (``_charge_global``):
        refused or invalid uploads from one address must not lock everyone else out.
        """
        wait = self._global.wait("*")
        if wait:
            raise Busy(f"the service has reached its hourly audit limit; try again in {wait:.0f} s",
                       retry_after=wait)
        wait = self._per_client.hit(client)
        if wait:
            raise Busy(f"too many audits from this address; try again in {wait:.0f} s", retry_after=wait)

    def _charge_global(self) -> None:
        wait = self._global.hit("*")
        if wait:
            raise Busy(f"the service has reached its hourly audit limit; try again in {wait:.0f} s",
                       retry_after=wait)

    @contextmanager
    def slot(self):
        """Hold one queue slot while a submission is validated or downloaded.

        Reserving under the lock closes the race in which many requests pass a capacity check at once
        and all get queued. The slot passes to the job when it is registered.
        """
        with self._lock:
            busy = self._active_locked() + self._reserved
            if busy >= self.capacity:
                raise Busy(f"{busy} audits are queued or running; try again shortly")
            self._reserved += 1
        try:
            yield
        finally:
            with self._lock:
                self._reserved -= 1

    def submit_file(self, data: bytes | Path, file_name: str, *, seed: int | None = None,
                    max_experiments: int | None = None, reserved: bool = False) -> Job:
        """Validate the workbook synchronously (so the caller gets 400/413 at once), then queue it."""
        if not reserved:
            self.sweep()
            with self.slot():
                return self.submit_file(data, file_name, seed=seed, max_experiments=max_experiments, reserved=True)
        file_name = display_name(file_name)
        limit = self.settings.max_experiments
        if max_experiments is not None and not 1 <= max_experiments <= limit:
            raise InvalidRequest(f"max_experiments must be between 1 and {limit}")
        audit_id, d = self.new_dir()
        src = d / SOURCE_NAME
        if isinstance(data, Path):
            src.write_bytes(data.read_bytes())
        else:
            src.write_bytes(data)
        try:
            load_workbook(src, file_name)  # raises UnsupportedWorkbook / TooLarge with every reason
            self._charge_global()
        except Exception:
            _remove_tree(d)
            raise
        (d / "meta.json").write_text(json.dumps({"file_name": file_name, "seed": seed,
                                                 "max_experiments": max_experiments}), encoding="utf-8")
        job = Job(id=audit_id, file_name=file_name, dir=d, seed=seed, max_experiments=max_experiments)
        _save_status(job)
        with self._lock:
            self._jobs[audit_id] = job
            self._trim()
        self._pool.submit(self._run, job)
        return job

    def submit_demo(self, variant: str = "buggy", **kw) -> Job:
        path = demo_path(variant)
        return self.submit_file(path, path.name, **kw)

    def _run(self, job: Job) -> None:
        job.status = "running"
        job.started = time.perf_counter()
        _save_status(job)
        held: list[dict[str, Any]] = []

        def emit(event: str, data: dict[str, Any]) -> None:
            # "done" is held back until the report is stored, so a client that fetches the report the
            # moment it sees "done" always gets it (audit B-4).
            if event == "done":
                held.append(data)
            else:
                job.emit(event, data)

        try:
            outcome = run_audit(job.source, file_name=job.file_name, settings=self.settings, emit=emit,
                                use_llm=self.use_llm, audit_id=job.id, out_dir=job.dir, seed=job.seed,
                                max_experiments=job.max_experiments)
            outcome.state.engines.clear()  # fixed-model engines from localize/pricing: not needed again
            job.outcome = outcome
            job.report = outcome.report
            job.status = "done"
            with self._lock:
                self._trim()
            job.emit("done", held[0] if held else {"audit_id": job.id, "findings": len(outcome.report.findings)})
        except UnsupportedWorkbook as e:
            job.error = {"message": "The workbook uses features outside the supported subset.",
                         "details": e.reasons}
            job.status = "failed"
            job.emit("error", job.error)
        except Exception as e:  # noqa: BLE001 - any failure must reach the client, not a log only
            log.exception("audit %s failed", job.id)
            job.error = {"message": f"Audit failed ({type(e).__name__}). Please try again; if it fails again, "
                                    "the workbook may use a layout Abattoir does not support yet.",
                         "details": []}
            job.status = "failed"
            job.emit("error", job.error)
        finally:
            _save_events(job)
            _save_status(job)
            job.finished.set()

    def _trim(self) -> None:
        """Forget the oldest finished jobs beyond ``keep`` (their files stay on disk).

        Only the newest KEEP_STATES finished jobs also keep their pipeline state (workbook, graph and
        engines, tens of MB each); older ones answer explain_cell and /fix from disk like a reloaded
        audit (final review M-11).
        """
        finished = [k for k, j in self._jobs.items() if j.terminal]
        for k in finished[: max(0, len(self._jobs) - self.keep)]:
            del self._jobs[k]
        finished = [j for j in self._jobs.values() if j.terminal and j.outcome is not None]
        for j in finished[: max(0, len(finished) - KEEP_STATES)]:
            j.outcome = None

    # ------------------------------------------------------------------ lookup

    def get(self, audit_id: str) -> Job:
        if not AUDIT_ID.match(audit_id or ""):
            raise NotFound(audit_id)
        with self._lock:
            job = self._jobs.get(audit_id)
        if job is not None:
            return job
        return self._load(audit_id)

    def _load(self, audit_id: str) -> Job:
        """An audit from disk: finished, failed, or cut off by a restart (audit B-3, M-5).

        The saved event log is replayed, so a reopened audit shows the same rules, progress and stages
        as it did live, not zeros.
        """
        d = self.root / audit_id
        if not d.is_dir():
            raise NotFound(audit_id)
        report_file = d / "report.json"
        status = _read_json(d / "status.json") or {}
        meta = _read_json(d / "meta.json") or {}
        report = None
        if report_file.is_file():
            try:
                report = AuditReport.model_validate_json(report_file.read_text(encoding="utf-8"))
            except ValueError:
                report = None
        file_name = report.file_name if report else status.get("file_name") or meta.get("file_name")
        if report is None and not status and not meta:
            raise NotFound(audit_id)
        job = Job(id=audit_id, file_name=file_name or "workbook.xlsx", dir=d)
        for e in _read_events(d):
            job.emit(e["event"], e["data"])
        if report is not None:
            job.status, job.report = "done", report
            if not any(e.event == "done" for e in job.events):
                job.emit("done", {"audit_id": audit_id, "findings": len(report.findings),
                                  "duration_s": report.duration_s, "replayed": True})
        else:
            job.status = "failed"
            job.error = status.get("error") or {
                "message": "This audit was interrupted by a server restart before it finished. Please run it again.",
                "details": []}
            if not any(e.event == "error" for e in job.events):
                job.emit("error", job.error)
        job.finished.set()
        with self._lock:
            self._jobs[audit_id] = job
            self._trim()
        return job

    def wait(self, audit_id: str, timeout: float | None = None) -> Job:
        job = self.get(audit_id)
        job.finished.wait(timeout)
        return job

    def done_report(self, audit_id: str) -> tuple[Job, AuditReport]:
        job = self.get(audit_id)
        if job.report is None:
            raise InvalidRequest(f"audit {audit_id} is {job.status}; no report yet")
        return job, job.report

    def download_path(self, audit_id: str, file_name: str | None = None) -> Path:
        job, report = self.done_report(audit_id)
        name = file_name or report.corrected_file
        # Only corrected workbooks are downloadable: not the upload, the report or the metadata (S-9).
        if (not name or "/" in name or "\\" in name or name.startswith(".")
                or not (name == report.corrected_file or is_corrected_name(name))):
            raise NotFound(name or "corrected file")
        path = job.dir / name
        if not path.is_file() or name == SOURCE_NAME:
            raise NotFound(name)
        return path

    # ------------------------------------------------------------------ explain_cell

    def _context(self, job: Job) -> CellContext:
        outcome = job.outcome  # read once: _trim may drop it from another thread
        if outcome is not None:
            s = outcome.state
            return CellContext(s.book, s.graph, s.layout, s.engine.baseline)
        with self._lock:
            ctx = self._contexts.get(job.id)
        if ctx is None:
            book = load_workbook(job.source, job.file_name)
            graph = build_graph(book)
            layout = detect_layout(book, graph)
            # The same engine the audit used, so explain_cell shows the values the report was built on
            # (second review M4): the compiled engine is used only if the audit itself used it.
            if (job.report and job.report.engine.get("recalc")) == FormulasEngine.name:
                engine = FormulasEngine(book)
            else:
                engine = select_engine(book, graph, verify=False).engine
            ctx = CellContext(book, graph, layout, engine.baseline)
            with self._lock:
                self._contexts[job.id] = ctx
                while len(self._contexts) > 8:
                    self._contexts.popitem(last=False)
        return ctx

    def explain_cell(self, audit_id: str, cell: str) -> CellExplanation:
        job, report = self.done_report(audit_id)
        ctx = self._context(job)
        ref = resolve_ref(cell, ctx.book.sheets)
        sheet, row, col = coords(ref)
        lay = ctx.layout.cell(ref)

        def linked(r: str) -> LinkedCell:
            return LinkedCell(ref=r, label=ctx.layout.describe(r), value=_jsonable(ctx.baseline.get(r)),
                              formula=ctx.book.formulas.get(r))

        neighbours = []
        sl = ctx.layout.sheets.get(sheet)
        if sl and col in sl.period_cols:
            cols = sorted(sl.period_cols)
            i = cols.index(col)
            for c in cols[max(0, i - NEIGHBOURS): i + NEIGHBOURS + 1]:
                r = make(sheet, row, c)
                neighbours.append(CellNeighbour(ref=r, col_header=sl.period_cols.get(c),
                                                formula=ctx.book.formulas.get(r),
                                                value=_jsonable(ctx.baseline.get(r))))
        rid = row_id(sheet, row)
        rules = [inv for inv in report.invariants if ref in inv.targets or rid in inv.targets]
        findings = [f.id for f in report.findings
                    if ref == f.culprit or ref in f.cells or any(s.ref == ref for s in f.trace)
                    or (f.fix is not None and ref in f.fix.edits)]
        return CellExplanation(
            audit_id=audit_id, ref=ref, label=ctx.layout.row_label(ref), period=ctx.layout.period(ref),
            period_kind=ctx.layout.period_kind(ref), role=lay.role.value if lay else "empty",
            formula=ctx.book.formulas.get(ref), value=_jsonable(ctx.baseline.get(ref)),
            precedents=[linked(r) for r in sorted(ctx.graph.precedents(ref), key=sort_key)[:MAX_LINKS]],
            dependents=[linked(r) for r in sorted(ctx.graph.dependents(ref), key=sort_key)[:MAX_LINKS]],
            row_neighbours=neighbours, rules=rules, findings=findings)

    # ------------------------------------------------------------------ apply_fix

    def apply_fix(self, audit_id: str, finding_ids: list[str] | None, base_url: str = "") -> FixResult:
        job, report = self.done_report(audit_id)
        by_id = {f.id: f for f in report.findings}
        wanted = list(dict.fromkeys(finding_ids)) if finding_ids else [f.id for f in report.findings if f.fix]
        skipped: dict[str, str] = {}
        applied: list[str] = []
        for fid in wanted:
            f = by_id.get(fid)
            if f is None:
                skipped[fid] = "no such finding"
            elif f.fix is None or not f.fix.edits:
                skipped[fid] = f"no automatic fix for a {f.kind.replace('_', ' ')}"
            else:
                applied.append(fid)
        if not applied:
            raise InvalidRequest("none of the selected findings has an automatic fix: "
                                 + "; ".join(f"{k}: {v}" for k, v in skipped.items()))
        all_fixable = [f.id for f in report.findings if f.fix and f.fix.edits]
        if sorted(applied) == sorted(all_fixable) and report.corrected_file:
            name = report.corrected_file
        else:
            name = corrected_name(report.file_name, applied)
            dest = job.dir / name
            with job.files_lock:  # two /fix calls on one audit must not prune each other's files (M5)
                if not dest.is_file():
                    # One file per requested subset of fixes: keep only the most recent few per audit (M-7).
                    subsets = sorted((p for p in job.dir.glob("*_abattoir_*.xlsx")
                                      if p.name != report.corrected_file), key=_mtime)
                    for old_file in subsets[: max(0, len(subsets) - MAX_SUBSET_FILES + 1)]:
                        old_file.unlink(missing_ok=True)
                    write_corrected(job.source, report.findings, dest, selected=set(applied),
                                    currency=report.model_map.currency)
        edits: dict = {}
        for fid in applied:
            edits.update(by_id[fid].fix.edits)
        outcome = job.outcome  # read once: _trim may drop it from another thread
        if outcome is not None:
            from abattoir.impact import combined_impacts

            impacts, basis = combined_impacts(outcome.state, edits), "combined"
        else:
            impacts = [i for fid in applied for i in by_id[fid].impacts]
            basis = "per_finding"
        return FixResult(audit_id=audit_id, applied=applied, skipped=skipped, file_name=name,
                         download_url=f"{base_url}/api/audits/{audit_id}/download?file={quote(name)}",
                         impacts=impacts, impacts_basis=basis if impacts else "none")

    # ------------------------------------------------------------------ summaries

    def summary(self, job: Job, base_url: str = "") -> AuditSummary:
        if job.report is None:
            return AuditSummary(audit_id=job.id, file_name=job.file_name, status="failed",
                                error=(job.error or {}).get("message", job.status),
                                warnings=list((job.error or {}).get("details", [])))
        r = job.report
        return AuditSummary(
            audit_id=r.audit_id, file_name=r.file_name, status="done", rules=len(r.invariants),
            experiments_run=r.experiments_run, experiments_failed=r.experiments_failed, duration_s=r.duration_s,
            findings=[FindingSummary(id=f.id, severity=f.severity, title=f.title, culprit=f.culprit, kind=f.kind,
                                     impact=headline_text(f.evidence.get("headline")), explanation=f.explanation,
                                     fixable=bool(f.fix and f.fix.edits)) for f in r.findings],
            report_uri=f"abattoir://audits/{r.audit_id}/report",
            download_url=f"{base_url}/api/audits/{r.audit_id}/download" if r.corrected_file else None,
            warnings=r.warnings)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


MAX_NAME_CHARS = 160


def display_name(file_name: str) -> str:
    """The upload's name as shown in reports: last path part, no control characters, at most 160 characters
    with its extension kept (audit B-13: a very long name must not break anything downstream)."""
    name = PurePosixPath((file_name or "").replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip() or "workbook.xlsx"
    if len(name) > MAX_NAME_CHARS:
        stem, dot, ext = name.rpartition(".")
        ext = dot + ext if dot and len(ext) <= 5 else ""
        name = (stem if ext else name)[: MAX_NAME_CHARS - len(ext) - 1] + "…" + ext
    return name


def headline_text(h: dict | None) -> str | None:
    """'FY2026 Revenue understated by $479,813 (24.3%) in Base' from a finding's engine headline."""
    if not h:
        return None
    pct = f" ({h['abs_pct_display']})" if h.get("abs_pct_display") else ""
    where = f" in {h['scenario']}" if h.get("scenario") else ""
    return f"{h['period']} {h['metric']} {h['direction']} by {h['abs_delta_display']}{pct}{where}"


def resolve_ref(cell: str, sheets: list[str]) -> str:
    """Accept 'Revenue!F16', "'P&L'!$H$7" or 'revenue!f16'; the sheet name is matched case-insensitively."""
    text = (cell or "").strip()
    if "!" not in text:
        raise InvalidRequest(f"{cell!r} is not a sheet-qualified cell reference such as Revenue!F16")
    sheet, addr = split(text)
    try:
        parse_cell(addr)
    except Exception as e:  # noqa: BLE001
        raise InvalidRequest(f"{cell!r} is not a single-cell reference") from e
    match = next((s for s in sheets if s == sheet), None) or next(
        (s for s in sheets if s.lower() == sheet.lower()), None)
    if match is None:
        raise NotFound(f"sheet {sheet!r} is not in the workbook")
    return f"{match}!{addr}"


def _jsonable(v: Any) -> float | str | bool | None:
    if v is None or isinstance(v, (bool, str)):
        return v
    f = as_float(v)
    return f if f is not None else str(v)


def _remove_tree(d: Path) -> None:
    for p in sorted(d.rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()
    d.rmdir()


__all__ = ["AuditManager", "Busy", "InvalidRequest", "Job", "NotFound", "demo_path", "headline_text",
           "resolve_ref"]
