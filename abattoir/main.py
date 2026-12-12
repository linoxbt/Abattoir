"""FastAPI entry point: one process serves /api, /mcp and the built frontend (spec §0.1 rule 6, §11).

Route order matters. Specific routes (/api, /assets, /) are registered first and
the MCP Starlette app is mounted at "/" last as a catch-all, so it only sees
/mcp. The MCP session manager must be started by *this* app's lifespan, because
a mounted sub-app's own lifespan never runs.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from abattoir import __version__
from abattoir.api import install_error_handlers, router as api_router
from abattoir.config import Settings, get_settings
from abattoir.orchestrator import AuditManager

WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"

_PLACEHOLDER_INDEX = """<!doctype html><html><head><meta charset="utf-8"><title>Abattoir</title></head>
<body style="background:#0b0d10;color:#e5e7eb;font-family:system-ui;padding:3rem">
<h1>Abattoir</h1><p>The frontend has not been built. API: <a style="color:#f87171" href="/api/health">/api/health</a>
&middot; MCP: <code>/mcp</code></p></body></html>"""


def mcp_transport_security(settings: Settings) -> TransportSecuritySettings:
    """Allow localhost plus the public host on /mcp.

    The SDK's default (when bound to 127.0.0.1) rejects any other Host header with
    421, which would block every client calling the deployed URL. DNS-rebinding
    protection stays on; the public host comes from PUBLIC_BASE_URL.
    """
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    if settings.public_host:
        hosts.append(settings.public_host)
        origins.append(f"https://{settings.public_host}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
    )


def create_app(mcp: MCPServer, settings: Settings | None = None, audits: AuditManager | None = None) -> FastAPI:
    settings = settings or get_settings()
    audits = audits or AuditManager(settings)
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=mcp_transport_security(settings),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with mcp.session_manager.run():
            yield
        audits.shutdown()

    app = FastAPI(title="Abattoir", version=__version__, lifespan=lifespan)
    app.state.audits = audits
    install_error_handlers(app)
    app.include_router(api_router, prefix="/api")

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
