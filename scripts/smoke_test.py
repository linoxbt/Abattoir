"""Phase 0 smoke test (spec Appendix B).

Run:  python scripts/smoke_test.py [--json out.json]

Checks, in order:
  1. env       Python >= 3.12 and every pinned library imports.
  2. recalc    A 3-sheet toy workbook (string scenario selector, IF, defined
               names, cross-sheet refs) recalculates in formulas to the same
               values as an independent Python computation and as LibreOffice.
  3. scenario  Setting the selector to a *string* ("Upside"/"Downside") through
               calculate(inputs=...) propagates through IF to downstream cells.
  4. rate      Recalcs per second on a demo-sized workbook with outputs
               restricted to 20 cells (spec §8.5 budget).
  5. gemini    A 3-field Pydantic schema returns valid JSON (SKIP without a key).
  6. mcp       A one-tool MCPServer mounted in the real FastAPI app factory is
               listed at /mcp by a second client; /api/health and / still
               resolve; the public Host is accepted and a foreign Host refused.

Exit code is 1 if any check FAILs. SKIP does not fail the run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openpyxl import Workbook, load_workbook  # noqa: E402
from openpyxl.utils import get_column_letter as col  # noqa: E402
from openpyxl.workbook.defined_name import DefinedName  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402

from abattoir.formulas_compat import formulas  # noqa: E402

TOL = 1e-6


@dataclass
class Result:
    name: str
    status: str = "PASS"  # PASS | FAIL | SKIP
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    seconds: float = 0.0


CHECKS: list[tuple[str, Callable[[Result, dict], None]]] = []


def check(name: str):
    def deco(fn):
        CHECKS.append((name, fn))
        return fn

    return deco


class Skip(Exception):
    pass


# --------------------------------------------------------------------------- helpers


def close(a: float, b: float) -> bool:
    return abs(a - b) <= max(TOL * max(abs(a), abs(b)), 1e-9)


def scalar(v: Any) -> Any:
    """formulas returns Ranges whose .value is a 2-D numpy array; unwrap a single cell."""
    val = getattr(v, "value", v)
    try:
        val = val[0][0]
    except (TypeError, IndexError, KeyError):
        pass
    if hasattr(val, "item"):
        val = val.item()
    return val


class KeyMap:
    """Bidirectional Sheet!A1 <-> exact formulas key map, built from a solution.

    formulas silently ignores an input whose key is not spelled exactly as in
    the model (e.g. sheet name in the wrong case), so keys are never built by
    hand: they are looked up here.
    """

    def __init__(self, solution_keys):
        self.to_key: dict[str, str] = {}
        for k in solution_keys:
            if ":" in k.split("!")[-1]:
                continue  # ranges
            sheet_part, cell = k.rsplit("!", 1)
            sheet = sheet_part.strip("'").split("]", 1)[-1]
            self.to_key[f"{sheet.upper()}!{cell.upper()}"] = k

    def key(self, ref: str) -> str:
        sheet, cell = ref.rsplit("!", 1)
        return self.to_key[f"{sheet.strip(chr(39)).upper()}!{cell.upper()}"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------------- toy workbook

QUARTERS = [f"Q{q} {y}" for y in (2025, 2026, 2027) for q in (1, 2, 3, 4)]
SCEN = {"Base": 1.00, "Upside": 1.15, "Downside": 0.85}
UNITS0, GROWTH, PRICE = 400, 0.06, 49.0


def build_toy(path: Path) -> None:
    wb = Workbook()
    a = wb.active
    a.title = "Assumptions"
    a["A1"] = "Toy Co — smoke model"
    a["A3"], a["B3"] = "Scenario", "Base"
    dv = DataValidation(type="list", formula1='"Base,Upside,Downside"', allow_blank=False)
    a.add_data_validation(dv)
    dv.add("B3")
    for i, (name, mult) in enumerate(SCEN.items()):
        a[f"A{5 + i}"], a[f"B{5 + i}"] = name, mult
    a["A9"], a["B9"] = "Scenario multiplier", '=IF(B3="Upside",B6,IF(B3="Downside",B7,B5))'
    a["A11"], a["B11"] = "Price", PRICE
    a["A12"], a["B12"] = "Quarterly growth", GROWTH
    wb.defined_names["Scenario"] = DefinedName("Scenario", attr_text="Assumptions!$B$3")
    wb.defined_names["ScenarioMult"] = DefinedName("ScenarioMult", attr_text="Assumptions!$B$9")

    r = wb.create_sheet("Revenue")
    r["A2"] = "Line item"
    r["A5"], r["A6"], r["A7"] = "Customers", "Revenue", "Total Revenue"
    for i, q in enumerate(QUARTERS):
        c = col(2 + i)
        r[f"{c}2"] = q
        r[f"{c}3"] = "A" if q.endswith("2025") else "F"
        if i == 0:
            r[f"{c}5"] = UNITS0
        elif i < 4:  # actuals are constants
            r[f"{c}5"] = round(UNITS0 * (1 + GROWTH) ** i)
        else:
            r[f"{c}5"] = f"={col(1 + i)}5*(1+Assumptions!$B$12*ScenarioMult)"
        r[f"{c}6"] = f"={c}5*Assumptions!$B$11*3"
        r[f"{c}7"] = f"=SUM({c}6:{c}6)"

    s = wb.create_sheet("Summary")
    s["A2"], s["A3"] = "Fiscal year", "Revenue"
    for j, fy in enumerate((2025, 2026, 2027)):
        c = col(2 + j)
        first, last = col(2 + 4 * j), col(5 + 4 * j)
        s[f"{c}2"] = f"FY{fy}"
        s[f"{c}3"] = f"=SUM(Revenue!{first}7:{last}7)"
    wb.save(path)


def expected_toy(scenario: str) -> dict[str, float]:
    """Independent pure-Python computation of the toy model."""
    mult = SCEN[scenario]
    units = []
    for i in range(12):
        if i == 0:
            units.append(UNITS0)
        elif i < 4:
            units.append(round(UNITS0 * (1 + GROWTH) ** i))
        else:
            units.append(units[-1] * (1 + GROWTH * mult))
    rev = [u * PRICE * 3 for u in units]
    out = {f"Revenue!{col(2 + i)}7": v for i, v in enumerate(rev)}
    for j in range(3):
        out[f"Summary!{col(2 + j)}3"] = sum(rev[4 * j : 4 * j + 4])
    out["Assumptions!B9"] = mult
    return out


def libreoffice_values(path: Path, refs: list[str]) -> dict[str, float] | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    outdir = Path(tempfile.mkdtemp(prefix="lo_"))
    subprocess.run(
        [soffice, "--headless", "--calc", "--convert-to", "xlsx:Calc MS Excel 2007 XML",
         "--outdir", str(outdir), str(path)],
        check=True, capture_output=True, timeout=120,
    )
    wb = load_workbook(outdir / path.name, data_only=True)
    vals = {}
    for ref in refs:
        sheet, cell = ref.split("!")
        vals[ref] = wb[sheet][cell].value
    return vals


# --------------------------------------------------------------------------- checks


@check("env")
def check_env(res: Result, ctx: dict) -> None:
    from abattoir.config import engine_versions

    if sys.version_info < (3, 12):
        raise AssertionError(f"Python 3.12+ required, got {sys.version}")
    versions = engine_versions()
    missing = [k for k, v in versions.items() if v == "missing"]
    if missing:
        raise AssertionError(f"missing packages: {missing}")
    res.data = {"python": sys.version.split()[0], **versions}
    res.detail = f"python {res.data['python']}, formulas {versions['formulas']}, mcp {versions['mcp']}"


@check("recalc")
def check_recalc(res: Result, ctx: dict) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="abattoir_smoke_"))
    path = tmp / "toy.xlsx"
    build_toy(path)
    t0 = time.perf_counter()
    xl = formulas.ExcelModel().loads(str(path)).finish()
    compile_s = time.perf_counter() - t0
    sol = xl.calculate()
    km = KeyMap(sol.keys())
    ctx.update(toy_path=path, toy_xl=xl, toy_km=km)

    exp = expected_toy("Base")
    mismatches = []
    for ref, want in exp.items():
        got = scalar(sol[km.key(ref)])
        if not close(float(got), want):
            mismatches.append(f"{ref}: formulas={got} python={want}")

    lo = libreoffice_values(path, list(exp))
    lo_checked = lo is not None
    if lo:
        for ref, want in lo.items():
            got = scalar(sol[km.key(ref)])
            if want is None or not close(float(got), float(want)):
                mismatches.append(f"{ref}: formulas={got} libreoffice={want}")
    if mismatches:
        raise AssertionError("; ".join(mismatches[:5]))
    res.data = {"cells": len(sol), "compile_s": round(compile_s, 3), "libreoffice_checked": lo_checked}
    res.detail = (
        f"{len(exp)} cells match python"
        + (" and LibreOffice" if lo_checked else " (LibreOffice not installed)")
        + f"; compile {compile_s:.2f}s"
    )


@check("scenario")
def check_scenario(res: Result, ctx: dict) -> None:
    xl, km = ctx.get("toy_xl"), ctx.get("toy_km")
    if xl is None:
        raise Skip("recalc check failed")
    sel = km.key("Assumptions!B3")
    targets = ["Assumptions!B9", "Revenue!M7", "Summary!D3", "Summary!B3"]
    outs = [km.key(t) for t in targets]
    for scen in ("Upside", "Downside"):
        sol = xl.calculate(inputs={sel: scen}, outputs=outs)
        exp = expected_toy(scen)
        for t, k in zip(targets, outs):
            got = float(scalar(sol[k]))
            if not close(got, exp[t]):
                raise AssertionError(f"{scen}: {t} = {got}, expected {exp[t]}")
    # FY2025 is all actuals: must not move with the scenario.
    base_fy25 = expected_toy("Base")["Summary!B3"]
    up = float(scalar(xl.calculate(inputs={sel: "Upside"}, outputs=[km.key("Summary!B3")])[km.key("Summary!B3")]))
    if not close(up, base_fy25):
        raise AssertionError("actual-period FY2025 moved with the scenario")

    # Document the hazard the KeyMap exists for: a mis-cased key is silently ignored.
    wrong = sel.replace("ASSUMPTIONS", "Assumptions")
    ignored = None
    if wrong != sel:
        sol = xl.calculate(inputs={wrong: "Upside"}, outputs=[km.key("Assumptions!B9")])
        ignored = close(float(scalar(sol[km.key("Assumptions!B9")])), 1.0)
    res.data = {"miscased_key_silently_ignored": ignored, "selector_key": sel}
    res.detail = "string selector propagates through IF; actuals stable" + (
        "; NOTE mis-cased keys are silently ignored -> always use KeyMap" if ignored else ""
    )


def build_rate_workbook(path: Path, sheets: int = 3, rows: int = 30, quarters: int = 12) -> None:
    """~1,300-cell model: same order of size as the demo model (spec §9)."""
    wb = Workbook()
    a = wb.active
    a.title = "Assumptions"
    a["B3"] = "Base"
    a["B9"] = '=IF(B3="Upside",1.15,IF(B3="Downside",0.85,1))'
    for i in range(rows):
        a[f"D{i + 1}"] = 10 + i
    for s in range(sheets):
        ws = wb.create_sheet(f"S{s}")
        for r in range(1, rows + 1):
            for c in range(2, 2 + quarters):
                if s == 0:
                    prev = f"Assumptions!$D${r}" if c == 2 else f"{col(c - 1)}{r}"
                    ws[f"{col(c)}{r}"] = f"={prev}*(1+0.02*Assumptions!$B$9)"
                else:
                    ws[f"{col(c)}{r}"] = f"=S{s - 1}!{col(c)}{r}*1.1"
            ws[f"{col(2 + quarters)}{r}"] = f"=SUM(B{r}:{col(1 + quarters)}{r})"
    wb.save(path)


@check("rate")
def check_rate(res: Result, ctx: dict) -> None:
    path = Path(tempfile.mkdtemp(prefix="abattoir_rate_")) / "rate.xlsx"
    build_rate_workbook(path)
    t0 = time.perf_counter()
    xl = formulas.ExcelModel().loads(str(path)).finish()
    compile_s = time.perf_counter() - t0
    sol = xl.calculate()
    km = KeyMap(sol.keys())
    inputs = [km.key(f"Assumptions!D{i}") for i in range(1, 31)]
    outputs = [km.key(f"S2!N{r}") for r in range(1, 21)]  # 20 restricted outputs

    n, t0 = 0, time.perf_counter()
    while time.perf_counter() - t0 < 3.0:
        xl.calculate(inputs={inputs[n % 30]: 10 + n * 0.01}, outputs=outputs)
        n += 1
    rate = n / (time.perf_counter() - t0)
    projected = int(rate * 60)
    res.data = {"cells": len(sol), "compile_s": round(compile_s, 3), "recalcs_per_s": round(rate, 1),
                "projected_experiments_60s": projected}
    res.detail = f"{rate:.1f} recalcs/s on {len(sol)} cells (20 outputs) -> ~{projected} experiments in 60 s"
    if projected < 1000:
        res.detail += "  [below 1,000 target: scale experiments per rule down, §8.5]"


class Probe(__import__("pydantic").BaseModel):
    company: str
    quarter_count: int
    has_scenarios: bool


@check("gemini")
def check_gemini(res: Result, ctx: dict) -> None:
    from abattoir.config import get_settings

    settings = get_settings()
    if not settings.gemini_api_key:
        raise Skip("GEMINI_API_KEY not set; LLM stages will use heuristic/template fallbacks")
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.gemini_api_key)
    prompt = ("A spreadsheet titled 'Helio Analytics Operating Model' has 12 quarterly columns and a "
              "Base/Upside/Downside selector. Return the company, the number of quarters and whether it has scenarios.")
    shapes = {
        "response_mime_type+response_json_schema": lambda: types.GenerateContentConfig(
            temperature=0.2, response_mime_type="application/json",
            response_json_schema=Probe.model_json_schema()),
        "response_mime_type+response_schema": lambda: types.GenerateContentConfig(
            temperature=0.2, response_mime_type="application/json", response_schema=Probe),
    }
    errors = []
    for model in (settings.gemini_model, settings.gemini_fallback_model):
        for shape_name, make in shapes.items():
            try:
                t0 = time.perf_counter()
                resp = client.models.generate_content(model=model, contents=prompt, config=make())
                probe = Probe.model_validate_json(resp.text)
                res.data = {"model": model, "config_shape": shape_name,
                            "latency_s": round(time.perf_counter() - t0, 2), "parsed": probe.model_dump()}
                res.detail = f"{model} via {shape_name}: {probe.model_dump()}"
                return
            except Exception as e:  # noqa: BLE001 - try the next shape/model
                errors.append(f"{model}/{shape_name}: {type(e).__name__}: {str(e)[:160]}")
    raise AssertionError(" | ".join(errors))


@check("mcp")
def check_mcp(res: Result, ctx: dict) -> None:
    import httpx
    import uvicorn
    from mcp.client import Client
    from mcp.server import MCPServer

    from abattoir.config import Settings
    from abattoir.main import create_app

    hello = MCPServer("abattoir-smoke")

    @hello.tool()
    def hello_tool(name: str = "judge") -> str:
        """Say hello."""
        return f"hello, {name}"

    public_host = "abattoir-smoke.example.com"
    settings = Settings(public_base_url=f"https://{public_host}")
    app = create_app(hello, settings)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 15
        while not server.started:
            if time.time() > deadline:
                raise AssertionError("uvicorn did not start")
            time.sleep(0.05)
        base = f"http://127.0.0.1:{port}"

        async def mcp_round_trip():
            async with Client(f"{base}/mcp") as client:
                tools = await client.list_tools()
                names = [t.name for t in tools.tools]
                called = await client.call_tool("hello_tool", {"name": "Lino"})
                return names, called

        names, called = asyncio.run(mcp_round_trip())
        if "hello_tool" not in names:
            raise AssertionError(f"hello_tool not listed at /mcp: {names}")
        text = " ".join(getattr(c, "text", "") for c in called.content)
        if "hello, Lino" not in text:
            raise AssertionError(f"unexpected tool result: {called}")

        health = httpx.get(f"{base}/api/health", timeout=10)
        index = httpx.get(f"{base}/", timeout=10)
        if health.status_code != 200 or not health.json().get("ok"):
            raise AssertionError(f"/api/health -> {health.status_code}")
        if index.status_code != 200 or "<html" not in index.text.lower():
            raise AssertionError(f"/ -> {index.status_code}")

        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "smoke", "version": "0"}}}
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        public = httpx.post(f"{base}/mcp", json=init, headers={**headers, "Host": public_host}, timeout=10)
        foreign = httpx.post(f"{base}/mcp", json=init, headers={**headers, "Host": "evil.example.net"}, timeout=10)
        if public.status_code == 421:
            raise AssertionError("public host refused on /mcp (421)")
        if foreign.status_code != 421:
            raise AssertionError(f"foreign host not refused on /mcp ({foreign.status_code})")
        res.data = {"tools": names, "public_host_status": public.status_code,
                    "foreign_host_status": foreign.status_code}
        res.detail = (f"tools={names}; /api/health 200; / 200; public Host {public.status_code}, "
                      f"foreign Host {foreign.status_code}")
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# --------------------------------------------------------------------------- runner


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", type=Path, help="also write results as JSON to this path")
    args = parser.parse_args()

    ctx: dict = {}
    results: list[Result] = []
    for name, fn in CHECKS:
        res = Result(name)
        t0 = time.perf_counter()
        try:
            fn(res, ctx)
        except Skip as e:
            res.status, res.detail = "SKIP", str(e)
        except Exception as e:  # noqa: BLE001 - a failing check must not stop the others
            res.status, res.detail = "FAIL", f"{type(e).__name__}: {e}"
            res.data["traceback"] = traceback.format_exc(limit=4)
        res.seconds = round(time.perf_counter() - t0, 2)
        results.append(res)
        print(f"[{res.status:4}] {res.name:9} {res.seconds:6.2f}s  {res.detail}", flush=True)

    failed = [r for r in results if r.status == "FAIL"]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks not failing"
          f" ({sum(r.status == 'SKIP' for r in results)} skipped)")
    if args.json:
        args.json.write_text(json.dumps([r.__dict__ for r in results], indent=2, default=str))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
