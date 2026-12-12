"""REST + SSE routes (spec §10).

The routes are thin: validation and HTTP status mapping live here, everything else in the
``AuditManager`` (orchestrator.py), which the MCP tools share, so both surfaces return the same data.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import PurePath
from typing import Any

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from abattoir import __version__
from abattoir.config import engine_versions, get_settings, link_base
from abattoir.ingest import MAX_BYTES, TooLarge, UnsupportedWorkbook
from abattoir.limits import client_ip
from abattoir.models import CellExplanation, FixResult
from abattoir.orchestrator import AuditManager, Busy, InvalidRequest, NotFound, demo_path

router = APIRouter()

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SSE_POLL_S = 0.1
SSE_KEEPALIVE_S = 15.0
ACCEPTED_SUFFIXES = (".xlsx",)


class ApiError(Exception):
    def __init__(self, status: int, error: str, message: str, details: list[str] | None = None):
        self.status, self.error, self.message, self.details = status, error, message, details or []


log = logging.getLogger("abattoir.api")


def error_response(status: int, error: str, message: str, details: list[str] | None = None) -> JSONResponse:
    return JSONResponse({"error": error, "message": message, "details": details or []}, status_code=status)


def install_error_handlers(app) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, e: ApiError):
        return error_response(e.status, e.error, e.message, e.details)

    @app.exception_handler(TooLarge)
    async def _large(_: Request, e: TooLarge):
        return error_response(413, "too_large", "The workbook is over a size limit.", e.reasons)

    @app.exception_handler(UnsupportedWorkbook)
    async def _unsupported(_: Request, e: UnsupportedWorkbook):
        return error_response(400, "unsupported", "The workbook uses features outside the supported subset.",
                              e.reasons)

    @app.exception_handler(Busy)
    async def _busy(_: Request, e: Busy):
        response = error_response(429, "busy", str(e))
        response.headers["Retry-After"] = str(int(max(1, e.retry_after)))
        return response

    @app.exception_handler(NotFound)
    async def _missing(_: Request, e: NotFound):
        return error_response(404, "not_found", f"Not found: {e}")

    @app.exception_handler(InvalidRequest)
    async def _invalid(_: Request, e: InvalidRequest):
        return error_response(400, "invalid_request", str(e))

    # Every error, including FastAPI's own, has the same JSON shape: {error, message, details} (audit M-10).
    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        details = [f"{'.'.join(str(p) for p in err.get('loc', ()) if p != 'body') or 'body'}: {err.get('msg', '')}"
                   for err in e.errors()][:20]
        return error_response(422, "invalid_request", "The request is not valid.", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "http_error")
        message = e.detail if isinstance(e.detail, str) else "Request failed."
        return error_response(e.status_code, code, message)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception):
        # Details go to the server log only; the client never sees exception text or paths (audit S-6).
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return error_response(500, "internal_error", "Something went wrong on the server. Please try again.")


def manager(request: Request) -> AuditManager:
    return request.app.state.audits


def base_url(request: Request) -> str:
    return link_base(get_settings(), request.headers.get("host"), request.url.scheme)


# --------------------------------------------------------------------------- health and demo


@router.get("/health")
def health(request: Request) -> dict:
    settings = get_settings()
    audits: AuditManager | None = getattr(request.app.state, "audits", None)
    return {
        "ok": True,
        "version": __version__,
        "engine": engine_versions(),
        "model": settings.gemini_model,
        "fallback_model": settings.gemini_fallback_model,
        "llm_enabled": settings.gemini_api_key is not None,
        "active_audits": audits.active() if audits else 0,
    }


@router.get("/demo-model")
def demo_model(variant: str = "buggy") -> FileResponse:
    path = demo_path(variant)
    return FileResponse(path, media_type=XLSX_MIME, filename=path.name)


# --------------------------------------------------------------------------- audits


class DemoRequest(BaseModel):
    demo: bool = True
    variant: str = "buggy"
    seed: int | None = None
    max_experiments: int | None = Field(default=None, ge=1)  # capped at ABATTOIR_MAX_EXPERIMENTS


# multipart framing around a MAX_BYTES file is a few hundred bytes; allow generous slack
MAX_BODY_BYTES = MAX_BYTES + 64 * 1024


def request_client(request: Request) -> str:
    return client_ip(request.headers, request.client.host if request.client else None)


async def _read_upload(upload) -> bytes:
    """Read at most MAX_BYTES (+1 to detect overflow) so a huge upload is refused without buffering it."""
    chunks, total = [], 0
    while chunk := await upload.read(1 << 16):
        total += len(chunk)
        if total > MAX_BYTES:
            raise TooLarge([f"file is over the {MAX_BYTES / 1e6:.0f} MB limit"])
        chunks.append(chunk)
    return b"".join(chunks)


def _optional_int(raw: Any, name: str) -> int | None:
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as e:
        raise ApiError(400, "invalid_request", f"{name} must be an integer") from e


@router.post("/audits", status_code=201)
async def create_audit(request: Request) -> dict:
    audits = manager(request)
    ctype = request.headers.get("content-type", "")
    audits.check_capacity()  # refuse before reading a large body when busy
    if ctype.startswith("multipart/form-data"):
        # Refuse an oversized body from its declared length, before Starlette spools it to disk (S-5).
        # A body without Content-Length is capped by the middleware in main.py as it streams.
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            raise TooLarge([f"upload is {int(declared) / 1e6:.1f} MB; the limit is {MAX_BYTES / 1e6:.0f} MB"])
        try:
            form = await request.form()
        except Exception as e:  # noqa: BLE001 - malformed multipart, or a body cut off by the size cap
            if getattr(request.state, "body_too_large", False):
                raise TooLarge([f"upload is over the {MAX_BYTES / 1e6:.0f} MB limit"]) from e
            raise ApiError(400, "invalid_request", "the multipart body could not be read") from e
        if getattr(request.state, "body_too_large", False):
            raise TooLarge([f"upload is over the {MAX_BYTES / 1e6:.0f} MB limit"])
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise ApiError(400, "invalid_request", "multipart field 'file' with an .xlsx workbook is required")
        name = PurePath(upload.filename or "workbook.xlsx").name
        if not name.lower().endswith(ACCEPTED_SUFFIXES):
            raise ApiError(400, "unsupported", "Only .xlsx workbooks are supported.",
                           [f"{name}: macro-enabled (.xlsm), legacy (.xls) and other formats are not supported"])
        audits.admit(request_client(request))  # only well-formed requests count against the limits
        data = await _read_upload(upload)
        job = await asyncio.to_thread(
            audits.submit_file, data, name, seed=_optional_int(form.get("seed"), "seed"),
            max_experiments=_optional_int(form.get("max_experiments"), "max_experiments"))
    elif ctype.startswith("application/json"):
        try:
            body = DemoRequest.model_validate(await request.json())
        except (ValueError, json.JSONDecodeError) as e:
            raise ApiError(400, "invalid_request", f"invalid JSON body: {e}") from e
        if not body.demo:
            raise ApiError(400, "invalid_request", "JSON requests audit the demo model; upload other files "
                                                   "as multipart/form-data")
        audits.admit(request_client(request))
        job = await asyncio.to_thread(audits.submit_demo, body.variant, seed=body.seed,
                                      max_experiments=body.max_experiments)
    else:
        raise ApiError(415, "unsupported_media_type",
                       "send multipart/form-data with a 'file' field, or JSON {\"demo\": true}")
    return {"audit_id": job.id, "status": job.status, "events": f"/api/audits/{job.id}/events"}


@router.get("/audits/{audit_id}")
def get_audit(audit_id: str, request: Request) -> dict:
    return manager(request).get(audit_id).snapshot()


def _sse(seq: int, event: str, data: dict) -> str:
    return f"id: {seq}\nevent: {event}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


@router.get("/audits/{audit_id}/events")
async def audit_events(audit_id: str, request: Request) -> StreamingResponse:
    """Replays every event so far, then streams new ones; closes after done/error.

    Reconnecting clients send Last-Event-ID and resume after that event.
    """
    job = manager(request).get(audit_id)
    try:
        start = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        start = 0

    async def stream():
        seq, last_write = start, time.monotonic()
        yield "retry: 2000\n\n"
        while True:
            for e in job.events_after(seq):
                seq = e.seq
                last_write = time.monotonic()
                yield _sse(e.seq, e.event, e.data)
            # finished is set only after the final done/error event is stored, so the stream never
            # closes in the instant between the status turning terminal and that event (Low-13).
            if job.finished.is_set() and not job.events_after(seq):
                return
            if await request.is_disconnected():
                return
            if time.monotonic() - last_write > SSE_KEEPALIVE_S:
                last_write = time.monotonic()
                yield ": keep-alive\n\n"
            await asyncio.sleep(SSE_POLL_S)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/audits/{audit_id}/download")
def download(audit_id: str, request: Request, file: str | None = None) -> FileResponse:
    path = manager(request).download_path(audit_id, file)
    return FileResponse(path, media_type=XLSX_MIME, filename=path.name)


@router.get("/audits/{audit_id}/cells/{ref:path}", response_model=CellExplanation)
async def explain_cell(audit_id: str, ref: str, request: Request) -> CellExplanation:
    return await asyncio.to_thread(manager(request).explain_cell, audit_id, ref)


class FixRequest(BaseModel):
    finding_ids: list[str] | None = None  # None: every finding with an automatic fix


@router.post("/audits/{audit_id}/fix", response_model=FixResult)
async def apply_fix(audit_id: str, body: FixRequest, request: Request) -> FixResult:
    return await asyncio.to_thread(manager(request).apply_fix, audit_id, body.finding_ids, base_url(request))
