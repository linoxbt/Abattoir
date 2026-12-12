"""MCP server (spec §11): the same audit, for agents, at /mcp (Streamable HTTP).

The tools call the AuditManager the REST API uses, so an agent and the web UI see identical results;
an audit started over MCP can be opened in the browser at /#/audit/<id>.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError  # reported to the client with its message
from mcp.types import ToolAnnotations

from abattoir.config import get_settings, link_base
from abattoir.fetch import FetchRefused, fetch_workbook
from abattoir.ingest import MAX_BYTES, TooLarge, UnsupportedWorkbook
from abattoir.limits import client_ip
from abattoir.models import AuditSummary, CellExplanation, FixResult, Invariant
from abattoir.orchestrator import AuditManager, Busy, InvalidRequest, NotFound

AUDIT_TIMEOUT_S = 90.0  # §11: audit_workbook must answer within the 90 s budget
STAGES = ["parse", "graph", "map", "rules", "experiment", "localize", "price", "narrate", "fix"]

INSTRUCTIONS = (
    "Abattoir audits financial-model .xlsx workbooks by testing them, not reading them: it infers the "
    "rules the model must obey from its row labels (totals add up, history does not move with the "
    "scenario switch, drivers propagate), perturbs inputs and recalculates the workbook hundreds of "
    "times, traces every failing rule to a culprit cell and prices the error with the model's own "
    "formulas. Start with audit_workbook (demo=true audits the bundled Helio Analytics model). Then "
    "use explain_cell on a culprit, list_rules to see what was tested, and apply_fix to get a "
    "corrected copy. Every number in a result was computed by the recalculation engine."
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _public_base(ctx: Context | None) -> str:
    headers = ctx.headers if ctx is not None else None
    return link_base(get_settings(), headers.get("host") if headers else None, "http")


def _decode_b64(data: str) -> bytes:
    if len(data) > (MAX_BYTES * 4) // 3 + 16:
        raise TooLarge([f"file is over the {MAX_BYTES / 1e6:.0f} MB limit"])
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ToolError(f"file_b64 is not valid base64: {e}") from e


def _xlsx_name(name: str, data: bytes) -> str:
    """URLs often lack an extension (export links); a zip body is treated as .xlsx and then validated."""
    if not name.lower().endswith((".xlsx", ".xlsm", ".xls")) and data[:2] == b"PK":
        return (name or "workbook") + ".xlsx"
    return name


def build_mcp_server(audits: AuditManager | None = None) -> MCPServer:
    mcp = MCPServer("abattoir", instructions=INSTRUCTIONS)
    if audits is None:
        return mcp  # bare server (smoke tests); the app always passes the shared manager

    def guard(fn):
        """Turn the orchestrator's exceptions into readable tool errors."""
        try:
            return fn()
        except TooLarge as e:
            raise ToolError("The workbook is over a size limit: " + "; ".join(e.reasons)) from e
        except UnsupportedWorkbook as e:
            raise ToolError("The workbook uses features outside the supported subset: " + "; ".join(e.reasons)) from e
        except (Busy, InvalidRequest, FetchRefused) as e:
            raise ToolError(str(e)) from e
        except NotFound as e:
            raise ToolError(f"Not found: {e}") from e

    @mcp.tool(
        title="Audit a financial-model workbook",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    async def audit_workbook(demo: bool = False, file_url: str | None = None, file_b64: str | None = None,
                             file_name: str | None = None, max_experiments: int | None = None,
                             ctx: Context | None = None) -> AuditSummary:
        """Audit a financial-model .xlsx by inferring rules from its labels and testing them with real
        recalculations. Returns findings with culprit cells and dollar impact.

        Give exactly one source: demo=true (the bundled Helio Analytics model with planted errors),
        file_url (https only, at most 5 MB) or file_b64 (the .xlsx bytes, base64; add file_name).
        """
        sources = sum([bool(demo), file_url is not None, file_b64 is not None])
        if sources != 1:
            raise ToolError("give exactly one of demo=true, file_url or file_b64")
        guard(audits.check_capacity)
        guard(lambda: audits.admit(client_ip(ctx.headers if ctx is not None else None, "mcp")))
        if demo:
            job = await asyncio.to_thread(lambda: guard(lambda: audits.submit_demo("buggy", max_experiments=max_experiments)))
        elif file_url is not None:
            def fetch_and_submit():
                with audits.slot():  # the download holds a queue slot, so slow servers count against capacity
                    data, name = fetch_workbook(file_url)
                    return audits.submit_file(data, _xlsx_name(name, data), max_experiments=max_experiments,
                                              reserved=True)
            job = await asyncio.to_thread(lambda: guard(fetch_and_submit))
        else:
            data = guard(lambda: _decode_b64(file_b64 or ""))
            name = _xlsx_name(file_name or "workbook.xlsx", data)
            job = await asyncio.to_thread(lambda: guard(lambda: audits.submit_file(
                data, name, max_experiments=max_experiments)))

        loop = asyncio.get_running_loop()
        deadline = loop.time() + AUDIT_TIMEOUT_S
        last_stage = None
        while not job.finished.is_set() and loop.time() < deadline:
            await asyncio.sleep(0.25)
            if ctx is not None and job.stage != last_stage and job.stage in STAGES:
                last_stage = job.stage
                try:
                    await ctx.report_progress(STAGES.index(job.stage), len(STAGES), f"stage: {job.stage}")
                except Exception:  # noqa: BLE001 - progress is best-effort; clients may not ask for it
                    pass
        base = _public_base(ctx)
        if not job.finished.is_set():
            return AuditSummary(audit_id=job.id, file_name=job.file_name, status="running",
                                report_uri=f"abattoir://audits/{job.id}/report",
                                warnings=[f"still running after {AUDIT_TIMEOUT_S:.0f}s; read the report resource "
                                          f"or open {base}/#/audit/{job.id} later"])
        summary = audits.summary(job, base)
        if summary.status == "done":
            summary.warnings = [f"open in the browser: {base}/#/audit/{job.id}/findings", *summary.warnings]
        return summary

    @mcp.tool(title="Explain a cell", annotations=READ_ONLY)
    async def explain_cell(audit_id: str, cell: str) -> CellExplanation:
        """Precedents, dependents, rules touching the cell, and any finding involving it.

        cell is sheet-qualified, e.g. "Revenue!F16" or "'P&L'!H6". Values are the engine's baseline.
        """
        return await asyncio.to_thread(lambda: guard(lambda: audits.explain_cell(audit_id, cell)))

    @mcp.tool(
        title="Write fixes into a corrected copy",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def apply_fix(audit_id: str, finding_ids: list[str], ctx: Context | None = None) -> FixResult:
        """Write the selected fixes into a corrected copy; returns a download URL and impacts.

        The uploaded workbook is never modified. Impacts are recalculated with all selected fixes applied
        together (current minus corrected, per key metric, period and scenario).
        """
        if not finding_ids:
            raise ToolError("name at least one finding id, e.g. [\"F-1\"]; list them with the audit's report")
        base = _public_base(ctx)
        return await asyncio.to_thread(lambda: guard(lambda: audits.apply_fix(audit_id, finding_ids, base)))

    @mcp.tool(title="List the inferred rules", annotations=READ_ONLY)
    async def list_rules(audit_id: str) -> list[Invariant]:
        """All invariants inferred for an audit, with their plain-English statements."""
        # Loading a report from disk parses JSON: keep it off the event loop that serves every request (perf).
        _, report = await asyncio.to_thread(lambda: guard(lambda: audits.done_report(audit_id)))
        return report.invariants

    @mcp.resource("abattoir://audits/{audit_id}/report", name="audit_report", mime_type="application/json",
                  description="The full audit report: model map, rules, results, findings with traces and impacts.")
    async def report(audit_id: str) -> str:
        def read() -> str:
            job = guard(lambda: audits.get(audit_id))
            if job.report is None:
                return json.dumps(job.snapshot())
            return job.report.model_dump_json(indent=1)

        return await asyncio.to_thread(read)

    return mcp
