"""MCP tools over real Streamable HTTP (spec §11), plus the file_url SSRF guard."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from mcp.client import Client

from abattoir.config import Settings
from abattoir.fetch import FetchRefused, check_url, fetch_workbook
from abattoir.ingest import TooLarge
from abattoir.main import create_app
from abattoir.mcp_server import build_mcp_server
from abattoir.orchestrator import AuditManager

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo" / "helio_model.xlsx"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    settings = dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path_factory.mktemp("data"),
                                   public_base_url=None)
    audits = AuditManager(settings, use_llm=False)
    app = create_app(build_mcp_server(audits), settings, audits)
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    deadline = time.time() + 15
    while not srv.started:
        assert time.time() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=10)


def run(base: str, steps):
    async def go():
        async with Client(f"{base}/mcp") as client:
            return await steps(client)

    return asyncio.run(go())


def structured(result):
    assert not result.is_error, result.content
    return result.structured_content


def test_tools_are_listed_with_annotations(server):
    async def steps(c):
        return (await c.list_tools()).tools, (await c.list_resource_templates()).resource_templates

    tools, templates = run(server, steps)
    by_name = {t.name: t for t in tools}
    assert set(by_name) == {"audit_workbook", "explain_cell", "apply_fix", "list_rules"}
    for name in ("audit_workbook", "explain_cell", "list_rules"):
        assert by_name[name].annotations.read_only_hint is True
    assert by_name["apply_fix"].annotations.destructive_hint is False
    assert by_name["audit_workbook"].output_schema is not None
    assert any(t.uri_template == "abattoir://audits/{audit_id}/report" for t in templates)


def test_demo_audit_then_explain_rules_fix_and_report(server):
    async def steps(c):
        summary = structured(await c.call_tool("audit_workbook", {"demo": True}))
        aid = summary["audit_id"]
        cell = structured(await c.call_tool("explain_cell", {"audit_id": aid, "cell": "Revenue!F16"}))
        rules = await c.call_tool("list_rules", {"audit_id": aid})
        fix = structured(await c.call_tool("apply_fix", {"audit_id": aid, "finding_ids": ["F-1", "F-2"]}))
        report = await c.read_resource(f"abattoir://audits/{aid}/report")
        return summary, cell, rules, fix, report

    summary, cell, rules, fix, report = run(server, steps)
    assert summary["status"] == "done" and summary["experiments_run"] > 0
    high_medium = [f for f in summary["findings"] if f["severity"] in ("high", "medium")]
    assert [f["culprit"] for f in high_medium] == ["Revenue!F16", "P&L!B11", "P&L!H6"]
    assert summary["findings"][0]["impact"].startswith("FY2026 Revenue understated by $479,813")
    assert cell["formula"] == "=SUM(F11:F13)" and "F-1" in cell["findings"]
    assert not rules.is_error and len(rules.structured_content["result"]) == summary["rules"]
    assert fix["applied"] == ["F-1", "F-2"] and fix["impacts_basis"] == "combined"
    assert fix["download_url"].startswith("http://127.0.0.1") and fix["file_name"].endswith("_F-1_F-2.xlsx")
    r = httpx.get(fix["download_url"], timeout=10)
    assert r.status_code == 200 and r.content[:2] == b"PK"
    body = json.loads(report.contents[0].text)
    assert body["audit_id"] == summary["audit_id"] and len(body["findings"]) == len(summary["findings"])


def test_file_b64_upload(server):
    data = base64.b64encode(DEMO.read_bytes()).decode()

    async def steps(c):
        return await c.call_tool("audit_workbook", {"file_b64": data, "file_name": "mine.xlsx",
                                                    "max_experiments": 200})

    s = structured(run(server, steps))
    assert s["file_name"] == "mine.xlsx" and s["experiments_run"] <= 200


def test_tool_errors_are_readable(server):
    async def steps(c):
        return [
            await c.call_tool("audit_workbook", {}),
            await c.call_tool("audit_workbook", {"demo": True, "file_url": "https://example.com/x.xlsx"}),
            await c.call_tool("audit_workbook", {"file_url": "http://example.com/x.xlsx"}),
            await c.call_tool("audit_workbook", {"file_b64": "!!!notbase64"}),
            await c.call_tool("explain_cell", {"audit_id": "000000000000", "cell": "A!B1"}),
            await c.call_tool("apply_fix", {"audit_id": "000000000000", "finding_ids": []}),
        ]

    results = run(server, steps)
    texts = [" ".join(getattr(x, "text", "") for x in r.content) for r in results]
    assert all(r.is_error for r in results)
    assert "exactly one" in texts[0] and "exactly one" in texts[1]
    assert "https" in texts[2]
    assert "base64" in texts[3]
    assert "Not found" in texts[4]
    assert "at least one finding" in texts[5]  # an empty list no longer means "apply every fix"


# --------------------------------------------------------------------------- SSRF guard


def resolver(table):
    return lambda host, port: table[host]


@pytest.mark.parametrize("url, addrs, reason", [
    ("http://example.com/a.xlsx", ["93.184.215.14"], "https"),
    ("https://127.0.0.1/a.xlsx", None, "non-public"),
    ("https://[::1]/a.xlsx", None, "non-public"),
    ("https://169.254.169.254/latest", None, "non-public"),
    ("https://localhost/a.xlsx", None, "private host"),
    ("https://user:pw@example.com/a.xlsx", ["93.184.215.14"], "credentials"),
    ("https://internal.example/a.xlsx", ["10.0.0.5"], "non-public"),
    ("https://mixed.example/a.xlsx", ["93.184.215.14", "192.168.1.4"], "non-public"),
    ("https://mapped.example/a.xlsx", ["::ffff:127.0.0.1"], "non-public"),
])
def test_check_url_refuses(url, addrs, reason):
    host = httpx.URL(url).host
    with pytest.raises(FetchRefused, match=reason):
        check_url(url, resolver({host: addrs or []}))


def test_check_url_accepts_public():
    assert check_url("https://files.example/a.xlsx", resolver({"files.example": ["93.184.215.14"]})) == "files.example"


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_fetch_follows_two_redirects_rechecking_each():
    public = resolver({"a.example": ["93.184.215.14"], "b.example": ["93.184.215.15"], "evil.example": ["10.1.1.1"]})

    def ok(request):
        if request.url.path == "/1":
            return httpx.Response(302, headers={"location": "https://b.example/2"})
        if request.url.path == "/2":
            return httpx.Response(302, headers={"location": "/model.xlsx"})
        return httpx.Response(200, content=b"PK\x03\x04data")

    data, name = fetch_workbook("https://a.example/1", resolve=public, client=_client(ok))
    assert data.startswith(b"PK") and name == "model.xlsx"

    def to_private(request):
        return httpx.Response(302, headers={"location": "https://evil.example/x.xlsx"})

    with pytest.raises(FetchRefused, match="non-public"):
        fetch_workbook("https://a.example/1", resolve=public, client=_client(to_private))

    def loop(request):
        return httpx.Response(302, headers={"location": "https://a.example/again"})

    with pytest.raises(FetchRefused, match="redirects"):
        fetch_workbook("https://a.example/1", resolve=public, client=_client(loop))


def test_fetch_enforces_size_while_streaming():
    public = resolver({"a.example": ["93.184.215.14"]})

    def big(request):
        return httpx.Response(200, content=b"0" * (5 * 1024 * 1024 + 1))

    with pytest.raises(TooLarge):
        fetch_workbook("https://a.example/big.xlsx", resolve=public, client=_client(big))

    def missing(request):
        return httpx.Response(404)

    with pytest.raises(FetchRefused, match="404"):
        fetch_workbook("https://a.example/x.xlsx", resolve=public, client=_client(missing))
