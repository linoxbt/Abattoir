"""Stage 9 — explain each finding in at most three sentences, with every number checked (spec §8.9).

Gemini sees only the finding's evidence JSON. Every number in its prose (integers, decimals,
percentages, currency, k/M/B suffixes) must match a number in the evidence after rounding to the
precision the prose shows, or appear verbatim in one of its strings (periods, formulas). A failure is
sent back once with the offending numbers; a second failure uses the deterministic template sentence.
So a number that reaches the reader always comes from the engine (§0.1 rule 1).
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import BaseModel, Field

from abattoir.llm import LLM

NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.$€£₦])"          # not glued to a cell ref (F16), a word or another number
    r"(?P<sign>[-−+])?(?P<cur>[$€£₦])?(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"(?:\s?(?P<scale>[kKmMbB])(?![A-Za-z]))?(?P<pct>\s?%)?"
)
SCALES = {"k": 1e3, "m": 1e6, "b": 1e9}


class Narration(BaseModel):
    explanation: str = Field(description="At most three sentences")


# ----------------------------------------------------------------------------- number validation


def _tokens(text: str) -> list[dict]:
    out = []
    for m in NUMBER.finditer(text):
        raw = m.group(0).strip()
        value = float(m.group("num").replace(",", "") + (m.group("dec") or ""))
        decimals = len(m.group("dec") or "") - 1 if m.group("dec") else 0
        scale = SCALES.get((m.group("scale") or "").lower(), 1.0)
        out.append({"raw": raw, "value": value, "decimals": max(decimals, 0), "scale": scale,
                    "pct": bool(m.group("pct"))})
    return out


def _numbers(obj: Any) -> list[float]:
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [float(obj)]
    if isinstance(obj, dict):
        return [x for v in obj.values() for x in _numbers(v)]
    if isinstance(obj, (list, tuple)):
        return [x for v in obj for x in _numbers(v)]
    return []


def _strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [x for v in obj.values() for x in _strings(v)]
    if isinstance(obj, (list, tuple)):
        return [x for v in obj for x in _strings(v)]
    return []


def unsupported_numbers(text: str, evidence: dict) -> list[str]:
    """Numbers in ``text`` that the evidence does not contain (empty list = the prose is safe)."""
    values = _numbers(evidence)
    verbatim = {t["value"] * t["scale"] for s in _strings(evidence) for t in _tokens(s)}
    bad = []
    for t in _tokens(text):
        shown = t["value"]
        if t["value"] * t["scale"] in verbatim and not t["pct"]:
            continue
        ok = False
        for v in values:
            for candidate in ((v * 100,) if t["pct"] else ()) + (v,):
                if round(abs(candidate) / t["scale"], t["decimals"]) == round(shown, t["decimals"]):
                    ok = True
                    break
            if ok:
                break
        if not ok and t["pct"] and shown in verbatim:
            ok = True
        if not ok:
            bad.append(t["raw"])
    return bad


# ----------------------------------------------------------------------------- templates


def impact_sentence(ev: dict) -> str:
    h = ev.get("headline")
    if not h:
        return ""
    where = "As saved" if h["scenario"] == ev.get("saved_scenario") else f"Under the {h['scenario']} scenario"
    return (f"{where}, {h['metric']} for {h['period']} is {h['current_display']} instead of "
            f"{h['corrected_display']}, {h['direction']} by {h['abs_delta_display']} ({h['abs_pct_display']}).")


def problem_sentence(ev: dict) -> str:
    kind, cell, item, periods = ev["kind"], ev["culprit"].split("!", 1)[1], ev["line_item"], ev.get("periods", "")
    if kind == "short_range":
        return (f"{item} in {periods} uses {ev.get('formula_before')} starting at {cell}, which leaves out "
                f"{' and '.join(ev.get('missing_labels', []))}.")
    if kind in ("invisible_hardcode", "hardcode"):
        same = (" It equals what the formula returns as saved, so it looks right today."
                if kind == "invisible_hardcode" else "")
        return f"{cell} ({item}, {periods}) holds the typed number {ev.get('typed_display')} instead of a formula.{same}"
    if kind == "scenario_leak":
        return (f"The {periods} actuals in {item} ({cell} onwards) are calculated from the scenario multiplier, "
                f"so switching scenarios rewrites history.")
    if kind == "pattern_break":
        return f"{cell} ({item}, {periods}) uses {ev.get('formula_before')} where the row's pattern gives {ev.get('formula_after')}."
    if kind == "declared_break":
        return f"{item} holds a one-time amount in {periods}."
    return f"{ev.get('title', item)}."


def fix_sentence(ev: dict) -> str:
    kind, cell, after = ev["kind"], ev["culprit"].split("!", 1)[1], ev.get("formula_after")
    if kind == "short_range":
        return f"The fix widens each total to cover every line, starting with {after}."
    if kind in ("invisible_hardcode", "hardcode", "broken_link"):
        return f"The fix restores the row's formula, {after}, so the cell follows its drivers again."
    if kind == "scenario_leak":
        return (f"The fix replaces each of these formulas with its value in the {ev.get('base_scenario') or 'Base'} "
                f"scenario, so history no longer depends on the scenario.")
    if kind == "pattern_break":
        return "The fix restores the row's pattern."
    if kind == "declared_break":
        return "Abattoir treats it as a declared non-recurring item, exempts it from pattern rules and does not flag it."
    if after is not None:
        return f"The fix sets {cell} to {after}."
    return "There is no automatic fix: the cell needs review."


def template(ev: dict) -> str:
    impact = impact_sentence(ev)
    if not impact and ev["kind"] in ("invisible_hardcode", "hardcode"):
        impact = "It stops responding when its drivers change."
    elif not impact and ev["kind"] == "pattern_break":
        impact = "It has no measured effect on the key metrics today."
    if ev["kind"] == "declared_break":
        impact = ""
    return " ".join(x for x in (problem_sentence(ev), impact, fix_sentence(ev)) if x)


# ----------------------------------------------------------------------------- LLM narration


def narrate_one(llm: LLM | None, ev: dict, file_sha: str) -> tuple[str, str]:
    """(explanation, source) where source is 'llm' or 'template'."""
    fallback = template(ev)
    if llm is None or ev.get("severity") == "info":  # nothing for the language model to add to an Info item
        return fallback, "template"
    feedback = None
    for _ in range(2):
        res = llm.generate(stage="narrate", prompt="narrate", payload=ev, schema=Narration, file_sha=file_sha,
                           feedback=feedback)
        if res.data is None:
            return fallback, "template"
        text = " ".join(res.data.explanation.split())
        bad = unsupported_numbers(text, ev)
        sentences = [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if s.strip()]
        if not bad and len(sentences) <= 3 and text:
            return text, "llm"
        problems = []
        if bad:
            problems.append(f"these numbers are not in the evidence: {', '.join(bad)}")
        if len(sentences) > 3:
            problems.append(f"{len(sentences)} sentences; at most three are allowed")
        feedback = "; ".join(problems) + ". Use only numbers exactly as they appear in the evidence."
    return fallback, "template"


MAX_NARRATED = 8  # Gemini explains the first eight findings (they arrive ranked); the rest use the template


def narrate_all(llm: LLM | None, evidences: list[dict], file_sha: str) -> list[tuple[str, str]]:
    if not evidences:
        return []
    asked = 0
    plan: list[LLM | None] = []
    for ev in evidences:
        use = llm if llm is not None and ev.get("severity") != "info" and asked < MAX_NARRATED else None
        asked += use is not None
        plan.append(use)
    with ThreadPoolExecutor(max_workers=min(4, len(evidences))) as pool:
        return list(pool.map(lambda pair: narrate_one(pair[0], pair[1], file_sha), zip(plan, evidences)))


def evidence_json(ev: dict) -> str:
    return json.dumps(ev, ensure_ascii=False, sort_keys=True)
