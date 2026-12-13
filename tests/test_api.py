"""REST + SSE contract (spec §10), run in-process without Gemini."""

from __future__ import annotations

import dataclasses
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.server import MCPServer

from abattoir.config import Settings
from abattoir.main import create_app
from abattoir.orchestrator import AuditManager, demo_path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo" / "helio_model.xlsx"


@pytest.fixture()
def settings(tmp_path):
    return dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path)


@pytest.fixture()
def client(settings):
    audits = AuditManager(settings, use_llm=False)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        yield c


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "event" in fields:
            out.append((fields["event"], json.loads(fields["data"])))
    return out


def run_demo(client, **body) -> tuple[str, list[tuple[str, dict]]]:
    r = client.post("/api/audits", json={"demo": True, **body})
    assert r.status_code == 201, r.text
    audit_id = r.json()["audit_id"]
    events = parse_sse(client.get(f"/api/audits/{audit_id}/events").text)
    return audit_id, events


def test_health_and_demo_download(client):
    h = client.get("/api/health").json()
    assert h["ok"] and h["llm_enabled"] is False and "formulas" in h["engine"]
    for variant in ("buggy", "clean"):
        r = client.get(f"/api/demo-model?variant={variant}")
        assert r.status_code == 200 and r.content[:2] == b"PK"
    assert client.get("/api/demo-model?variant=nope").status_code == 400


def test_demo_audit_streams_real_events_and_finishes(client):
    audit_id, events = run_demo(client)
    kinds = [e for e, _ in events]
    assert kinds[-1] == "done"
    stages = [d["stage"] for e, d in events if e == "stage" and d["status"] == "started"]
    assert stages[:5] == ["parse", "graph", "map", "rules", "experiment"]
    assert {"localize", "price", "narrate", "fix"} <= set(stages)
    assert all("t" in d for _, d in events)
    progress = [d for e, d in events if e == "progress"]
    # The counter only ever reports real recalculations, and it never goes backwards.
    counts = [p["experiments"] for p in progress]
    assert counts == sorted(counts) and counts[-1] > 0
    rules = [d for e, d in events if e == "rule"]
    assert rules and all(d["statement"] for d in rules)
    findings = [d for e, d in events if e == "finding"]
    assert [f["culprit"] for f in findings[:3]] == ["Revenue!F16", "P&L!B11", "P&L!H6"]

    snap = client.get(f"/api/audits/{audit_id}").json()
    assert snap["status"] == "done" and snap["error"] is None
    report = snap["report"]
    assert report["experiments_run"] == counts[-1]
    assert len(report["findings"]) == len(findings)


def test_events_resume_after_last_event_id(client):
    audit_id, events = run_demo(client)
    r = client.get(f"/api/audits/{audit_id}/events", headers={"Last-Event-ID": "5"})
    resumed = parse_sse(r.text)
    assert len(resumed) == len(events) - 5 and resumed[-1][0] == "done"


def test_cell_explanation_download_and_fix(client):
    audit_id, _ = run_demo(client)
    cell = client.get(f"/api/audits/{audit_id}/cells/revenue!$f$16").json()
    assert cell["ref"] == "Revenue!F16" and cell["formula"] == "=SUM(F11:F13)"
    assert {p["ref"] for p in cell["precedents"]} == {"Revenue!F11", "Revenue!F12", "Revenue!F13"}
    assert "F-1" in cell["findings"] and cell["rules"]
    assert any(n["ref"] == "Revenue!F16" for n in cell["row_neighbours"])
    assert client.get(f"/api/audits/{audit_id}/cells/Nope!A1").status_code == 404
    assert client.get(f"/api/audits/{audit_id}/cells/F16").status_code == 400

    r = client.get(f"/api/audits/{audit_id}/download")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "helio_model_abattoir.xlsx" in r.headers["content-disposition"]

    fix = client.post(f"/api/audits/{audit_id}/fix", json={"finding_ids": ["F-1", "F-4", "F-99"]}).json()
    assert fix["applied"] == ["F-1"]
    assert set(fix["skipped"]) == {"F-4", "F-99"}
    assert fix["impacts_basis"] == "combined" and fix["impacts"]
    r = client.get(f"/api/audits/{audit_id}/download", params={"file": fix["file_name"]})
    assert r.status_code == 200
    assert client.get(f"/api/audits/{audit_id}/download", params={"file": "../meta.json"}).status_code == 404
    assert client.get(f"/api/audits/{audit_id}/download", params={"file": "source.xlsx"}).status_code == 404


def test_upload_errors(client):
    r = client.post("/api/audits", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and r.json()["error"] == "unsupported"
    r = client.post("/api/audits", files={"file": ("fake.xlsx", b"not a zip", "application/octet-stream")})
    assert r.status_code == 400 and r.json()["details"]
    big = io.BytesIO(b"0" * (5 * 1024 * 1024 + 10))
    r = client.post("/api/audits", files={"file": ("big.xlsx", big, "application/octet-stream")})
    assert r.status_code == 413 and r.json()["error"] == "too_large"
    r = client.post("/api/audits", content=b"x", headers={"content-type": "text/plain"})
    assert r.status_code == 415
    assert client.get("/api/audits/000000000000").status_code == 404
    assert client.get("/api/audits/../../etc").status_code == 404


def test_upload_audit(client):
    with open(DEMO, "rb") as f:
        r = client.post("/api/audits", files={"file": ("helio_model.xlsx", f, "application/octet-stream")},
                        data={"max_experiments": "300"})
    assert r.status_code == 201
    audit_id = r.json()["audit_id"]
    events = parse_sse(client.get(f"/api/audits/{audit_id}/events").text)
    assert events[-1][0] == "done"
    report = client.get(f"/api/audits/{audit_id}").json()["report"]
    assert report["experiments_run"] <= 300 and report["file_name"] == "helio_model.xlsx"


def test_busy_returns_429(client):
    audits = client.app.state.audits
    audits._active_locked = lambda: audits.capacity  # the binding check counts jobs under the lock
    r = client.post("/api/audits", json={"demo": True})
    assert r.status_code == 429 and r.json()["error"] == "busy"


def test_finished_audit_survives_restart(settings):
    first = AuditManager(settings, use_llm=False)
    job = first.submit_demo("buggy")
    first.wait(job.id, timeout=60)
    assert job.status == "done"

    fresh = AuditManager(settings, use_llm=False)  # a new process: nothing in memory
    with TestClient(create_app(MCPServer("t"), settings, fresh)) as c:
        snap = c.get(f"/api/audits/{job.id}").json()
        assert snap["status"] == "done" and len(snap["report"]["findings"]) == len(job.report.findings)
        assert parse_sse(c.get(f"/api/audits/{job.id}/events").text)[-1][0] == "done"
        cell = c.get(f"/api/audits/{job.id}/cells/Revenue!F16").json()
        assert cell["value"] == pytest.approx(job.outcome.state.engine.baseline["Revenue!F16"])
        fix = c.post(f"/api/audits/{job.id}/fix", json={"finding_ids": ["F-1"]}).json()
        assert fix["impacts_basis"] == "per_finding" and fix["applied"] == ["F-1"]


def test_reloaded_audit_replays_its_events(settings):
    """Audit B-3: a reopened audit shows the same rules and progress it showed live, not zeros."""
    first = AuditManager(settings, use_llm=False)
    job = first.submit_demo("buggy")
    first.wait(job.id, timeout=60)
    live = [(e.event, e.data) for e in job.events]

    fresh = AuditManager(settings, use_llm=False)
    with TestClient(create_app(MCPServer("t"), settings, fresh)) as c:
        replay = parse_sse(c.get(f"/api/audits/{job.id}/events").text)
    names = [name for name, _ in replay]
    assert names == [name for name, _ in live]
    assert names.count("rule_result") > 0 and "progress" in names
    assert names[-1] == "done"


def test_done_is_sent_only_after_the_report_is_stored(settings):
    """Audit B-4: a client that fetches the report the moment it sees "done" always gets it."""
    seen: list[bool] = []
    manager = AuditManager(settings, use_llm=False)

    job = manager.submit_demo("buggy")
    orig_emit = job.emit

    def spy(event, data):
        if event == "done":
            seen.append(job.report is not None and job.status == "done")
        orig_emit(event, data)

    job.emit = spy  # the worker may already be running; "done" comes at the end, well after this
    manager.wait(job.id, timeout=60)
    assert seen == [True]


def test_failed_audit_stays_failed_after_restart(settings, monkeypatch):
    """Audit M-5: a failure is saved, so a reload reports the same error rather than "not found"."""
    import abattoir.orchestrator as orch

    def boom(*a, **kw):
        raise RuntimeError("secret internal detail")

    manager = AuditManager(settings, use_llm=False)
    monkeypatch.setattr(orch, "run_audit", boom)
    job = manager.submit_demo("buggy")
    manager.wait(job.id, timeout=60)
    assert job.status == "failed" and "secret" not in job.error["message"]  # S-6: no internals leak
    monkeypatch.undo()

    fresh = AuditManager(settings, use_llm=False)
    with TestClient(create_app(MCPServer("t"), settings, fresh)) as c:
        snap = c.get(f"/api/audits/{job.id}").json()
        assert snap["status"] == "failed" and snap["error"]["message"] == job.error["message"]
        assert parse_sse(c.get(f"/api/audits/{job.id}/events").text)[-1][0] == "error"


def test_audit_cut_off_by_a_restart_reports_it(settings):
    """Audit M-5: an audit that was running when the server stopped says so, instead of hanging."""
    manager = AuditManager(settings, use_llm=False)
    audit_id, d = manager.new_dir()
    (d / "status.json").write_text(json.dumps({"status": "running", "file_name": "m.xlsx", "error": None}))
    (d / "events.jsonl").write_text(json.dumps({"event": "stage", "data": {"stage": "ingest"}}) + "\n")
    with TestClient(create_app(MCPServer("t"), settings, AuditManager(settings, use_llm=False))) as c:
        snap = c.get(f"/api/audits/{audit_id}").json()
        assert snap["status"] == "failed" and "restart" in snap["error"]["message"]
        events = parse_sse(c.get(f"/api/audits/{audit_id}/events").text)
        assert [n for n, _ in events] == ["stage", "error"]


def test_a_very_long_file_name_is_audited(settings):
    """Audit B-13: a 300-character name crashed the fix stage with "File name too long" and leaked the path."""
    manager = AuditManager(settings, use_llm=False)
    long_name = "q" * 300 + ".xlsx"
    job = manager.submit_file(demo_path("buggy"), long_name)
    manager.wait(job.id, timeout=60)
    assert job.status == "done", job.error
    assert len(job.file_name) <= 160 and job.file_name.endswith(".xlsx")
    assert len(job.report.corrected_file.encode()) < 120
    fix = manager.apply_fix(job.id, ["F-1", "F-2"])
    assert manager.download_path(job.id, fix.file_name).is_file()


def test_only_corrected_workbooks_can_be_downloaded(settings):
    """Audit S-9: the download endpoint served report.json and meta.json labelled as workbooks."""
    manager = AuditManager(settings, use_llm=False)
    job = manager.submit_demo("buggy")
    manager.wait(job.id, timeout=60)
    with TestClient(create_app(MCPServer("t"), settings, manager)) as c:
        assert c.get(f"/api/audits/{job.id}/download").status_code == 200
        for name in ("report.json", "meta.json", "status.json", "events.jsonl", "source.xlsx"):
            assert c.get(f"/api/audits/{job.id}/download", params={"file": name}).status_code == 404, name


def test_errors_share_one_json_shape(settings):
    """Audit M-10: validation errors and unknown /api paths used FastAPI's or the MCP mount's own formats."""
    with TestClient(create_app(MCPServer("t"), settings, AuditManager(settings, use_llm=False))) as c:
        r = c.get("/api/no/such/thing")
        assert r.status_code == 404 and r.json()["error"] == "not_found"
        r = c.post("/api/audits/abc123abc123/fix", json={"finding_ids": "F-1"})
        assert r.status_code == 422
        body = r.json()
        assert body["error"] == "invalid_request" and body["details"] and "finding_ids" in body["details"][0]


def test_unexpected_errors_do_not_leak_internals(settings, monkeypatch):
    """Audit S-6: an unhandled exception answers a generic JSON 500, never its text."""
    manager = AuditManager(settings, use_llm=False)
    monkeypatch.setattr(manager, "explain_cell", lambda *a: (_ for _ in ()).throw(OSError("/secret/path")))
    with TestClient(create_app(MCPServer("t"), settings, manager), raise_server_exceptions=False) as c:
        r = c.get("/api/audits/abc123abc123/cells/A1")
        assert r.status_code == 500 and r.json()["error"] == "internal_error"
        assert "/secret" not in r.text


def test_download_links_ignore_a_forged_host(settings):
    """Audit S-8: without PUBLIC_BASE_URL, a Host header must not choose where download links point."""
    from abattoir.config import link_base

    open_settings = dataclasses.replace(settings, public_base_url=None)
    assert link_base(open_settings, "evil.example") == ""
    assert link_base(open_settings, "127.0.0.1:8000") == "http://127.0.0.1:8000"
    assert link_base(dataclasses.replace(settings, public_base_url="https://a.example/"), "evil.example") == "https://a.example"


def test_only_recent_audits_keep_their_pipeline_state_in_memory(settings):
    from abattoir.orchestrator import KEEP_STATES
    from abattoir.patch import MAX_CACHED_ENGINES, cached_patched_engine

    audits = AuditManager(settings, use_llm=False)
    ids = [audits.submit_demo(max_experiments=20).id for _ in range(KEEP_STATES + 2)]
    for audit_id in ids:
        assert audits.wait(audit_id, 120).status == "done"
    kept = [audit_id for audit_id in ids if audits.get(audit_id).outcome is not None]
    assert kept == ids[-KEEP_STATES:]
    oldest = ids[0]
    assert audits.explain_cell(oldest, "P&L!H6").formula is None  # answered from disk
    result = audits.apply_fix(oldest, ["F-1"])
    assert result.applied == ["F-1"] and result.impacts_basis == "per_finding"

    state = audits.get(ids[-1]).outcome.state
    assert not state.engines  # cleared when the audit finished
    for n in range(MAX_CACHED_ENGINES + 5):
        cached_patched_engine(state, {"Assumptions!B3": float(n)})
    assert len(state.engines) == MAX_CACHED_ENGINES
    audits.shutdown()


def test_mcp_allows_every_configured_public_host(monkeypatch):
    """A front end that proxies /mcp (Vercel in front of Render) arrives with the backend's Host header:
    both hosts must pass DNS-rebinding protection, and an unknown host must still be refused."""
    from abattoir.main import mcp_transport_security

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://abattoir.vercel.app")
    monkeypatch.setenv("ABATTOIR_EXTRA_HOSTS", "https://abattoir-x.onrender.com/, other.example.com ,")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "abattoir-x.onrender.com")
    monkeypatch.delenv("RAILWAY_PUBLIC_DOMAIN", raising=False)
    s = Settings()
    assert s.public_hosts == ("abattoir.vercel.app", "abattoir-x.onrender.com", "other.example.com")
    sec = mcp_transport_security(s)
    for host in s.public_hosts:
        assert host in sec.allowed_hosts
        assert f"https://{host}" in sec.allowed_origins
    assert "evil.example" not in sec.allowed_hosts

    monkeypatch.delenv("PUBLIC_BASE_URL")
    monkeypatch.delenv("ABATTOIR_EXTRA_HOSTS")
    monkeypatch.delenv("RENDER_EXTERNAL_HOSTNAME")
    assert Settings().public_hosts == ()
