"""FastAPI entry point: one process serves /api, /mcp and the built frontend (spec §0.1 rule 6, §11).

Route order matters. Specific routes (/api, /assets, /) are registered first and
the MCP Starlette app is mounted at "/" last as a catch-all, so it only sees
/mcp. The MCP session manager must be started by *this* app's lifespan, because
a mounted sub-app's own lifespan never runs.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from abattoir import __version__
from abattoir.api import MAX_BODY_BYTES, install_error_handlers, router as api_router
from abattoir.config import Settings, get_settings
from abattoir.ingest import MAX_BYTES
from abattoir.limits import SlidingWindow, client_ip
from abattoir.orchestrator import AuditManager, NotFound

WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"

_PLACEHOLDER_INDEX = """<!doctype html><html><head><meta charset="utf-8"><title>Abattoir</title></head>
<body style="background:#0b0d10;color:#e5e7eb;font-family:system-ui;padding:3rem">
<h1>Abattoir</h1><p>The frontend has not been built. API: <a style="color:#f87171" href="/api/health">/api/health</a>
&middot; MCP: <code>/mcp</code></p></body></html>"""


def mcp_transport_security(settings: Settings) -> TransportSecuritySettings:
    """Allow localhost plus the public host on /mcp.

    The SDK's default (when bound to 127.0.0.1) rejects any other Host header with
    421, which would block every client calling the deployed URL. DNS-rebinding
    protection stays on; the public hosts come from PUBLIC_BASE_URL and ABATTOIR_EXTRA_HOSTS
    (plus the platform's own domain), so a proxying front end and the backend's URL both work.
    """
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    for host in settings.public_hosts:
        hosts.append(host)
        origins.append(f"https://{host}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
    )


class GuardMiddleware:
    """Per-client request rate limit on /api and /mcp, and a streaming cap on upload bodies (S-2, S-5).

    Pure ASGI so that SSE streams pass through untouched.
    """

    def __init__(self, app, settings: Settings):
        self.app = app
        self.requests = SlidingWindow(settings.requests_per_minute, 60)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        limited = (path.startswith("/api/") and path != "/api/health") or path.startswith("/mcp")
        if limited:
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
            client = scope.get("client")
            wait = self.requests.hit(client_ip(headers, client[0] if client else None))
            if wait:
                body = json.dumps({"error": "rate_limited", "message": "too many requests; slow down",
                                   "details": []}).encode()
                await send({"type": "http.response.start", "status": 429, "headers": [
                    (b"content-type", b"application/json"), (b"retry-after", str(int(wait)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        method = scope.get("method")
        if method in BODY_METHODS and path.startswith("/api/") and path != "/api/audits":
            # Every other API body is a few hundred bytes of JSON (finding ids). Read it here, capped,
            # so a client streaming hundreds of MB at /fix is cut off before anything parses it (S-11).
            return await self._small_body(scope, receive, send)
        if method == "POST" and path == "/api/audits":
            seen = 0

            async def capped_receive():
                nonlocal seen
                message = await receive()
                if message["type"] == "http.request":
                    seen += len(message.get("body", b""))
                    if seen > MAX_BODY_BYTES:
                        scope.setdefault("state", {})["body_too_large"] = True
                        return {"type": "http.request", "body": b"", "more_body": False}
                return message

            return await self.app(scope, capped_receive, send)
        return await self.app(scope, receive, send)


    async def _small_body(self, scope, receive, send):
        headers = dict(scope.get("headers", []))
        declared = headers.get(b"content-length", b"").decode("latin-1").strip()
        if declared.isdigit() and int(declared) > MAX_SMALL_BODY_BYTES:
            return await _too_large(send)
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_SMALL_BODY_BYTES:
                return await _too_large(send)
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()  # after the body: wait for disconnect, as Starlette expects

        return await self.app(scope, replay, send)


async def _too_large(send) -> None:
    body = json.dumps({"error": "too_large", "message": f"request body over {MAX_SMALL_BODY_BYTES // 1024} KB",
                       "details": []}).encode()
    await send({"type": "http.response.start", "status": 413, "headers": [
        (b"content-type", b"application/json"), (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_SMALL_BODY_BYTES = 64 * 1024
# file_b64 carries a whole workbook: base64 of the 5 MB upload limit, plus the JSON-RPC envelope. The SDK's
# default (4 MiB) refused files the docs promise to accept.
MCP_MAX_BODY_BYTES = (MAX_BYTES + 2) // 3 * 4 + 64 * 1024


def create_app(mcp: MCPServer, settings: Settings | None = None, audits: AuditManager | None = None) -> FastAPI:
    settings = settings or get_settings()
    audits = audits or AuditManager(settings)
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        max_request_body_size=MCP_MAX_BODY_BYTES,
        max_sessions=500,
        transport_security=mcp_transport_security(settings),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Expired audits go at startup too, in the background so a large volume never delays boot (M-7).
        asyncio.get_running_loop().run_in_executor(None, audits.sweep, True)
        async with mcp.session_manager.run():
            yield
        audits.shutdown()

    app = FastAPI(title="Abattoir", version=__version__, lifespan=lifespan)
    app.state.audits = audits
    app.add_middleware(GuardMiddleware, settings=settings)
    install_error_handlers(app)
    app.include_router(api_router, prefix="/api")

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def unknown_api(rest: str):
        # Without this, unknown /api paths fall through to the MCP mount and get a plain-text 404 (M-10).
        raise NotFound(f"/api/{rest}")

    if (WEB_DIST / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def index():
        index_file = WEB_DIST / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return HTMLResponse(_PLACEHOLDER_INDEX)

    app.mount("/", mcp_app)  # serves MCP at /mcp; must stay last
    return app


def _build_default_app() -> FastAPI:
    from abattoir.mcp_server import build_mcp_server

    settings = get_settings()
    audits = AuditManager(settings)
    return create_app(build_mcp_server(audits), settings, audits)


app = _build_default_app()
