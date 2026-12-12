"""Abuse limits for the public deployment (audit S-2, S-3, S-4, S-5)."""

from __future__ import annotations

import dataclasses
import io
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.server import MCPServer

from abattoir import llm as llm_mod
from abattoir.config import Settings
from abattoir.fetch import FetchRefused, fetch_workbook
from abattoir.limits import DailyBudget, SlidingWindow, client_ip
from abattoir.main import create_app
from abattoir.narrate import MAX_NARRATED, narrate_all
from abattoir.orchestrator import AuditManager, Busy

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo" / "helio_model.xlsx"


def make(tmp_path, **overrides):
    settings = dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path, **overrides)
    return settings, AuditManager(settings, use_llm=False)


# --------------------------------------------------------------------------- building blocks


def test_sliding_window_counts_per_key_and_recovers():
    now = [0.0]
    w = SlidingWindow(2, 60, clock=lambda: now[0])
    assert w.hit("a") == 0 and w.hit("a") == 0
    assert w.hit("a") == 60  # third within the window: wait for the oldest to expire
    assert w.hit("b") == 0  # other keys are independent
    now[0] = 61
    assert w.hit("a") == 0
    assert SlidingWindow(0, 60).hit("x") == 0  # a limit of 0 disables the check


def test_client_ip_uses_the_proxy_appended_entry():
    assert client_ip({"x-forwarded-for": "6.6.6.6, 203.0.113.9"}, "x") == "203.0.113.9"
    assert client_ip({}, "10.0.0.1") == "10.0.0.1"
    assert client_ip(None) == "unknown"


def test_daily_budget_resets_each_day():
    day = ["d1"]
    b = DailyBudget(2, today=lambda: day[0])
    assert b.take() and b.take() and not b.take()
    day[0] = "d2"
    assert b.take() and b.used == 1


# --------------------------------------------------------------------------- admission


def test_capacity_cannot_be_overrun_by_concurrent_submissions(tmp_path, monkeypatch):
    settings, audits = make(tmp_path, audits_per_ip=0, audits_per_hour=0)
    gate = threading.Event()
    real = audits._run

    def slow_run(job):  # hold every job so that none finishes during the test
        gate.wait(10)
        real(job)

    monkeypatch.setattr(audits, "_run", slow_run)
    data = DEMO.read_bytes()
    ok, busy = [], []
    barrier = threading.Barrier(12)

    def submit():
        barrier.wait()
        try:
            ok.append(audits.submit_file(data, "m.xlsx", max_experiments=50))
        except Busy:
            busy.append(1)

    threads = [threading.Thread(target=submit) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    gate.set()
    for job in ok:  # let the held jobs finish inside the test, not during interpreter shutdown
        job.finished.wait(120)
    assert len(ok) == audits.capacity and len(busy) == 12 - audits.capacity
    assert all(job.status == "done" for job in ok)


def test_per_ip_audit_limit_answers_429_with_retry_after(tmp_path):
    settings, audits = make(tmp_path, audits_per_ip=2)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        h = {"x-forwarded-for": "198.51.100.7"}
        started = []
        for _ in range(2):
            r = c.post("/api/audits", json={"demo": True, "max_experiments": 20}, headers=h)
            assert r.status_code == 201
            started.append(r.json()["audit_id"])
        r = c.post("/api/audits", json={"demo": True}, headers=h)
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
        assert r.json()["error"] == "busy"
        # Another address is not affected.
        other = c.post("/api/audits", json={"demo": True, "max_experiments": 20},
                       headers={"x-forwarded-for": "198.51.100.8"})
        assert other.status_code == 201
        for audit_id in started + [other.json()["audit_id"]]:
            assert audits.wait(audit_id, 120).status == "done"


def test_request_rate_limit_covers_api_but_not_health(tmp_path):
    settings, audits = make(tmp_path, requests_per_minute=3)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        codes = [c.get("/api/audits/nope").status_code for _ in range(4)]
        assert codes[:3] == [404, 404, 404] and codes[3] == 429
        assert c.get("/api/health").status_code == 200


def test_oversized_upload_is_refused_without_reading_it(tmp_path):
    settings, audits = make(tmp_path)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        body = io.BytesIO(b"PK" + b"0" * (6 * 1024 * 1024))
        r = c.post("/api/audits", files={"file": ("big.xlsx", body, "application/octet-stream")})
        assert r.status_code == 413, r.text


def test_streamed_upload_without_length_is_cut_off(tmp_path):
    settings, audits = make(tmp_path)
    app = create_app(MCPServer("t"), settings, audits)
    boundary = "b0undary"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"x.xlsx\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode()

    def chunks():  # no Content-Length: the middleware must count bytes as they arrive
        yield head
        for _ in range(7):
            yield b"0" * (1024 * 1024)
        yield f"\r\n--{boundary}--\r\n".encode()

    with TestClient(app) as c:
        r = c.post("/api/audits", content=chunks(),
                   headers={"content-type": f"multipart/form-data; boundary={boundary}"})
        assert r.status_code == 413, r.text


# --------------------------------------------------------------------------- fetch (S-4)


def _resolver(mapping):
    return lambda host, port: mapping.get(host, [])


def test_fetch_connects_to_the_checked_address_and_keeps_the_host_name():
    seen = {}

    def handler(request):
        seen.update(host=request.url.host, header=request.headers["host"],
                    sni=request.extensions.get("sni_hostname"))
        return httpx.Response(200, content=b"PK\x03\x04")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetch_workbook("https://files.example/m.xlsx", resolve=_resolver({"files.example": ["93.184.215.14"]}),
                   client=client)
    assert seen == {"host": "93.184.215.14", "header": "files.example", "sni": "files.example"}


def test_fetch_has_an_overall_deadline(monkeypatch):
    monkeypatch.setattr("abattoir.fetch.DEADLINE_S", 0.2)

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(50):
                time.sleep(0.02)
                yield b"x"

    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Drip())))
    with pytest.raises(FetchRefused, match="longer than"):
        fetch_workbook("https://a.example/m.xlsx", resolve=_resolver({"a.example": ["93.184.215.14"]}),
                       client=client)


def test_fetch_errors_do_not_echo_exception_text():
    def boom(request):
        raise httpx.ConnectError("secret internal detail")

    client = httpx.Client(transport=httpx.MockTransport(boom))
    with pytest.raises(FetchRefused) as e:
        fetch_workbook("https://a.example/m.xlsx", resolve=_resolver({"a.example": ["93.184.215.14"]}),
                       client=client)
    assert "secret" not in str(e.value) and "ConnectError" in str(e.value)


# --------------------------------------------------------------------------- Gemini spend (S-3)


def test_daily_gemini_budget_stops_network_calls(tmp_path, monkeypatch):
    settings = dataclasses.replace(Settings(), gemini_api_key="dummy", data_dir=tmp_path, llm_daily_calls=1)
    monkeypatch.setattr(llm_mod, "_budget", None)
    llm = llm_mod.LLM(settings, cache_dir=tmp_path)
    calls = []

    class FakeModels:
        def generate_content(self, **kw):
            calls.append(kw)
            raise RuntimeError("network down")

    llm._client = type("C", (), {"models": FakeModels()})()
    from abattoir.narrate import Narration

    first = llm.generate(stage="s", prompt="narrate", payload={"a": 1}, schema=Narration, file_sha="x")
    second = llm.generate(stage="s", prompt="narrate", payload={"a": 2}, schema=Narration, file_sha="x")
    assert len(calls) == 1
    assert first.error and "network down" not in first.error  # transport text is not echoed
    assert second.error.endswith("daily Gemini call limit reached")


def test_narration_asks_gemini_for_at_most_eight_findings(monkeypatch):
    monkeypatch.setattr("abattoir.narrate.template", lambda ev: "t")
    asked = []

    class Recorder:
        def generate(self, **kw):
            asked.append(kw["payload"]["id"])
            return llm_mod.LLMResult(error="off")

    evidences = [{"id": i, "severity": "high"} for i in range(MAX_NARRATED + 5)]
    evidences.insert(0, {"id": "info", "severity": "info"})
    out = narrate_all(Recorder(), evidences, "sha")
    assert len(out) == len(evidences)
    assert sorted(asked) == list(range(MAX_NARRATED))


# --------------------------------------------------------------------------- final review (S-11, S-12)


def test_ipv6_clients_are_keyed_by_their_slash_64():
    assert client_ip({"x-forwarded-for": "2001:db8:1:2:aaaa::1"}) == client_ip({"x-forwarded-for": "2001:db8:1:2::9"})
    assert client_ip({"x-forwarded-for": "2001:db8:1:2::1"}) != client_ip({"x-forwarded-for": "2001:db8:1:3::1"})
    assert client_ip({}, "::ffff:203.0.113.9") == "203.0.113.9"


def test_sliding_window_wait_records_nothing():
    w = SlidingWindow(1, 60, clock=lambda: 0.0)
    assert w.wait("a") == 0 and w.wait("a") == 0
    assert w.hit("a") == 0 and w.wait("a") == 60


@pytest.mark.parametrize("path", ["/api/audits/0123456789abcdef/fix", "/api/nope"])
def test_large_bodies_to_other_api_routes_are_refused(tmp_path, path):
    settings, audits = make(tmp_path)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        big = b'{"finding_ids": ["' + b"F" * (200 * 1024) + b'"]}'
        r = c.post(path, content=big, headers={"content-type": "application/json"})
        assert r.status_code == 413 and r.json()["error"] == "too_large"

        def chunks():  # no Content-Length: counted as it streams
            for _ in range(10):
                yield b" " * (32 * 1024)

        r = c.post(path, content=chunks(), headers={"content-type": "application/json"})
        assert r.status_code == 413


def test_small_bodies_still_reach_the_handlers(tmp_path):
    settings, audits = make(tmp_path)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        r = c.post("/api/audits/0123456789abcdef/fix", json={"finding_ids": ["F-1"]})
        assert r.status_code == 404  # handled (unknown audit), not refused by the cap


def test_junk_requests_do_not_spend_any_audit_budget(tmp_path):
    settings, audits = make(tmp_path, audits_per_ip=2, audits_per_hour=2)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        attacker = {"x-forwarded-for": "198.51.100.66"}
        for _ in range(10):
            assert c.post("/api/audits", content=b"x", headers={**attacker, "content-type": "text/plain"}).status_code == 415
            assert c.post("/api/audits", files={"file": ("a.xls", b"x")}, headers=attacker).status_code == 400
        r = c.post("/api/audits", json={"demo": True, "max_experiments": 20}, headers={"x-forwarded-for": "198.51.100.1"})
        assert r.status_code == 201
        assert audits.wait(r.json()["audit_id"], 120).status == "done"


def test_invalid_workbooks_spend_only_the_senders_budget(tmp_path):
    settings, audits = make(tmp_path, audits_per_ip=3, audits_per_hour=2)
    with TestClient(create_app(MCPServer("t"), settings, audits)) as c:
        attacker = {"x-forwarded-for": "198.51.100.66"}
        codes = [c.post("/api/audits", files={"file": ("a.xlsx", b"not a zip")}, headers=attacker).status_code
                 for _ in range(5)]
        assert codes[:3] == [400, 400, 400] and codes[3] == 429  # their own limit, after three tries
        ids = []
        for ip in ("198.51.100.1", "198.51.100.2"):  # the global budget is untouched by the failures
            r = c.post("/api/audits", json={"demo": True, "max_experiments": 20}, headers={"x-forwarded-for": ip})
            assert r.status_code == 201
            ids.append(r.json()["audit_id"])
        r = c.post("/api/audits", json={"demo": True}, headers={"x-forwarded-for": "198.51.100.3"})
        assert r.status_code == 429  # two real audits spent the hourly budget of two
        for audit_id in ids:
            assert audits.wait(audit_id, 120).status == "done"


def test_mcp_accepts_a_body_large_enough_for_a_five_mb_workbook():
    from abattoir.ingest import MAX_BYTES
    from abattoir.main import MCP_MAX_BODY_BYTES

    assert MCP_MAX_BODY_BYTES >= len(__import__("base64").b64encode(b"\0" * MAX_BYTES)) + 1024


# --------------------------------------------------------------------------- deadline on Gemini calls (M-10)


def _fake_llm(tmp_path, monkeypatch, seen):
    settings = dataclasses.replace(Settings(), gemini_api_key="dummy", data_dir=tmp_path, llm_daily_calls=0)
    monkeypatch.setattr(llm_mod, "_budget", None)
    llm = llm_mod.LLM(settings, cache_dir=tmp_path)

    class FakeModels:
        def generate_content(self, **kw):
            seen.append(kw["config"].http_options)
            raise RuntimeError("timeout")

    llm._client = type("C", (), {"models": FakeModels()})()
    return llm


def test_no_gemini_call_starts_after_the_stop_time(tmp_path, monkeypatch):
    from abattoir.narrate import Narration

    seen = []
    llm = _fake_llm(tmp_path, monkeypatch, seen)
    llm.stop_at = time.perf_counter() + 1.0
    r = llm.generate(stage="s", prompt="narrate", payload={"a": 1}, schema=Narration, file_sha="x")
    assert not seen and "time budget" in r.error


def test_a_gemini_call_near_the_stop_time_gets_a_shorter_timeout(tmp_path, monkeypatch):
    from abattoir.narrate import Narration

    seen = []
    llm = _fake_llm(tmp_path, monkeypatch, seen)
    llm.stop_at = time.perf_counter() + 12.0
    llm.generate(stage="s", prompt="narrate", payload={"a": 1}, schema=Narration, file_sha="x")
    assert seen and seen[0] is not None and seen[0].timeout <= 12_000


def test_the_audit_sets_gemini_stop_times_inside_its_deadline(tmp_path, monkeypatch):
    from abattoir import audit as audit_mod

    stops = []
    settings = dataclasses.replace(Settings(), gemini_api_key="dummy", data_dir=tmp_path, audit_budget_s=90)

    class Spy(llm_mod.LLM):
        def generate(self, **kw):
            stops.append((kw["stage"], self.stop_at - time.perf_counter()))
            return llm_mod.LLMResult(error="offline")

    audit_mod.run_audit(DEMO, settings=settings, llm=Spy(settings, cache_dir=tmp_path))
    by_stage = {}
    for stage, left in stops:
        by_stage.setdefault(stage, left)
    assert by_stage["map"] <= 90 - 30 + 1
    assert all(left <= 90 for _, left in stops)
