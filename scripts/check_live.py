"""Check a deployed Abattoir end to end (spec §14, Phase 5/6 checkpoints).

    python scripts/check_live.py https://abattoir-....up.railway.app

1. /api/health and the index page answer.
2. The buggy demo audit over REST + SSE finishes within 90 s and reports B1-B3 (+ the Info decoy);
   an uploaded workbook is audited and an unsupported one refused with a reason.
3. The clean variant has zero High/Medium findings.
4. A second client over MCP (/mcp, audit_workbook demo=true) gets the same three culprits.
Exit code 0 only if every check passes.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

EXPECTED = ["Revenue!F16", "P&L!B11", "P&L!H6"]
BUDGET_S = 90.0


def sse_events(client: httpx.Client, url: str) -> list[tuple[str, dict]]:
    events, name = [], None
    with client.stream("GET", url, timeout=BUDGET_S + 30) as r:
        for line in r.iter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: ") and name:
                events.append((name, json.loads(line[6:])))
                name = None
    return events


def rest_audit(client: httpx.Client, base: str, variant: str) -> tuple[dict, float, list]:
    t0 = time.perf_counter()
    r = client.post(f"{base}/api/audits", json={"demo": True, "variant": variant})
    r.raise_for_status()
    audit_id = r.json()["audit_id"]
    events = sse_events(client, f"{base}/api/audits/{audit_id}/events")
    elapsed = time.perf_counter() - t0
    snap = client.get(f"{base}/api/audits/{audit_id}").json()
    return snap, elapsed, events


async def mcp_audit(base: str) -> dict:
    from mcp.client import Client

    async with Client(f"{base}/mcp") as c:
        tools = sorted(t.name for t in (await c.list_tools()).tools)
        res = await c.call_tool("audit_workbook", {"demo": True})
        if res.is_error:
            raise AssertionError(" ".join(getattr(x, "text", "") for x in res.content))
        return {"tools": tools, "summary": res.structured_content}


def main() -> int:
    base = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= cond
        print(f"[{'PASS' if cond else 'FAIL'}] {name}{': ' + detail if detail else ''}")

    with httpx.Client(timeout=30) as client:
        h = client.get(f"{base}/api/health").json()
        check("health", h.get("ok") is True, f"v{h.get('version')} llm={h.get('llm_enabled')} model={h.get('model')}")
        idx = client.get(f"{base}/")
        check("index", idx.status_code == 200 and "<div id=\"root\">" in idx.text)

        snap, elapsed, events = rest_audit(client, base, "buggy")
        rep = snap.get("report") or {}
        culprits = [f["culprit"] for f in rep.get("findings", []) if f["severity"] in ("high", "medium")]
        check("demo audit finishes", snap.get("status") == "done", f"{elapsed:.1f}s wall, {rep.get('duration_s')}s server")
        check("within 90 s", elapsed <= BUDGET_S, f"{elapsed:.1f}s")
        check("B1-B3 found", culprits == EXPECTED, f"{culprits}")
        kinds = {e for e, _ in events}
        check("SSE stream complete", {"stage", "rule", "progress", "finding", "done"} <= kinds, f"{len(events)} events")
        for f in rep.get("findings", []):
            h = f["evidence"].get("headline")
            line = f"{h['period']} {h['metric']} {h['direction']} by {h['abs_delta_display']} ({h['scenario']})" if h else "-"
            print(f"       {f['id']} {f['severity']:<6} {f['culprit']:<12} {line}  [{f['evidence'].get('explanation_source')}]")
        print(f"       rules={len(rep.get('invariants', []))} experiments={rep.get('experiments_run')} "
              f"llm={rep.get('engine', {}).get('llm')}")
        d = client.get(f"{base}/api/audits/{snap['audit_id']}/download")
        check("corrected workbook downloads", d.status_code == 200 and d.content[:2] == b"PK", f"{len(d.content)} bytes")

        demo = Path(__file__).resolve().parent.parent / "demo" / "helio_model.xlsx"
        t0 = time.perf_counter()
        with open(demo, "rb") as fh:
            up = client.post(f"{base}/api/audits", files={"file": ("uploaded_model.xlsx", fh)},
                             data={"max_experiments": "400"})
        if up.status_code == 201:
            sse_events(client, f"{base}/api/audits/{up.json()['audit_id']}/events")
            usnap = client.get(f"{base}/api/audits/{up.json()['audit_id']}").json()
            urep = usnap.get("report") or {}
            check("upload path", usnap.get("status") == "done" and urep.get("experiments_run", 0) <= 400,
                  f"{urep.get('file_name')}, {urep.get('experiments_run')} recalcs, {time.perf_counter() - t0:.1f}s")
        else:
            check("upload path", False, f"HTTP {up.status_code} {up.text[:200]}")
        bad = client.post(f"{base}/api/audits", files={"file": ("notes.xlsm", b"PK")})
        check("unsupported upload refused", bad.status_code == 400, bad.json().get("details", [""])[0])

        snap, elapsed, _ = rest_audit(client, base, "clean")
        hm = [f for f in (snap.get("report") or {}).get("findings", []) if f["severity"] in ("high", "medium")]
        check("clean variant: zero High/Medium", snap.get("status") == "done" and not hm, f"{len(hm)} found, {elapsed:.1f}s")

    t0 = time.perf_counter()
    try:
        m = asyncio.run(mcp_audit(base))
        s = m["summary"]
        mc = [f["culprit"] for f in s["findings"] if f["severity"] in ("high", "medium")]
        check("MCP tools listed", m["tools"] == ["apply_fix", "audit_workbook", "explain_cell", "list_rules"], str(m["tools"]))
        check("MCP audit_workbook demo", mc == EXPECTED, f"{mc} in {time.perf_counter() - t0:.1f}s")
    except Exception as e:  # noqa: BLE001
        check("MCP round trip", False, f"{type(e).__name__}: {e}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
