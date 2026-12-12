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
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import BaseModel, Field

from abattoir.llm import LLM

NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.$€£₦])"          # not glued to a cell ref (F16), a word or another number
    r"(?P<sign>[-−+])?(?P<cur>[$€£₦])?(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"(?:\s?(?P<scale>thousand|million|billion|mn|bn|[kKmMbB])(?![A-Za-z]))?(?P<pct>\s?%)?"
)
SCALES = {"k": 1e3, "m": 1e6, "b": 1e9, "thousand": 1e3, "million": 1e6, "billion": 1e9, "mn": 1e6, "bn": 1e9}

# Currency written as a code or a prefixed symbol ("US$9.9M", "USD 12.5M", "EUR5m"). The number is glued
# to letters, so without this it would be skipped as if it were a cell reference and never checked.
_CURRENCY_CODE = re.compile(
    r"(?<![A-Za-z])(?:(?:US|C|A|NZ|HK|S)\$|(?:USD|EUR|GBP|NGN|CAD|AUD|JPY|CHF|ZAR|KES|GHS|INR|CNY)\s?(?=[\d.]))")

# Direction words must agree with the measured impact: an "overstated" for an understatement is a
# wrong claim even when every number in the sentence is right.
_DIRECTION = {"understated": ("understat", "too low", "underestimat", "deflat", "lowball"),
              "overstated": ("overstat", "too high", "overestimat", "inflat", "exaggerat")}

# Amounts written in words cannot be checked against the evidence, so they are refused outright.
_SPELLED = re.compile(r"\b(?:a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|"
                      r"thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|half(?: a)?|several|a few)"
                      r"[\s-]+(?:hundred|thousand|million|billion)s?\b", re.I)
MAX_ROUNDING = 0.05  # a rounded figure may differ from the evidence by at most 5% ($520k is not "$1M")


def _normalize_currency(text: str) -> str:
    return _CURRENCY_CODE.sub("$", text)


class Narration(BaseModel):
    explanation: str = Field(description="At most three sentences")


# ----------------------------------------------------------------------------- number validation


def _tokens(text: str) -> list[dict]:
    out = []
    for m in NUMBER.finditer(_normalize_currency(text)):
        raw = m.group(0).strip()
        value = float(m.group("num").replace(",", "") + (m.group("dec") or ""))
        decimals = len(m.group("dec") or "") - 1 if m.group("dec") else 0
        scale = SCALES.get((m.group("scale") or "").lower(), 1.0)
        sign = {"-": -1, "−": -1, "+": 1}.get(m.group("sign") or "", 0)  # 0: no sign written
        out.append({"raw": raw, "value": value, "decimals": max(decimals, 0), "scale": scale,
                    "pct": bool(m.group("pct")), "sign": sign})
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
    """Numbers in ``text`` that the evidence does not contain (empty list = the prose is safe).

    A number written without a sign may match an evidence value of either sign (prose says "understated
    by $480k" for a delta of -480k). A number written with a sign must match a value of that sign.
    """
    values = _numbers(evidence)
    # A percentage may only stand for a ratio (a fraction, or a field already in percent such as delta_pct),
    # never for a row number or a count that happens to share its digits.
    pct_values = [v * 100 for v in values if abs(v) <= 1.5] + _pct_fields(evidence)
    verbatim_tokens = [t for s in _strings(evidence) for t in _tokens(s)]
    verbatim = {t["value"] * t["scale"] for t in verbatim_tokens}
    signed_verbatim = {t["value"] * t["scale"] * t["sign"] for t in verbatim_tokens if t["sign"]}
    bad = [m.group(0) for m in _SPELLED.finditer(text)]
    for t in _tokens(text):
        shown = t["value"]
        if t["sign"]:
            if shown * t["scale"] * t["sign"] in signed_verbatim and not t["pct"]:
                continue
            pool = [v for v in (pct_values if t["pct"] else values) if (v < 0) == (t["sign"] < 0) and v != 0]
        else:
            if shown * t["scale"] in verbatim and not t["pct"]:
                continue
            pool = pct_values if t["pct"] else values
        ok = any(_rounds_to(abs(v), shown, t) for v in pool)
        if not ok and t["pct"] and not t["sign"] and shown in verbatim:
            ok = True
        if not ok:
            bad.append(t["raw"])
    return bad


def _rounds_to(value: float, shown: float, t: dict) -> bool:
    """``shown`` (with the token's scale and decimals) is ``value`` rounded, and close to it."""
    if round(value / t["scale"], t["decimals"]) != round(shown, t["decimals"]):
        return False
    full = shown * t["scale"]
    return value == full or abs(value - full) <= MAX_ROUNDING * max(abs(value), abs(full))


def _pct_fields(obj: Any, key: str = "") -> list[float]:
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [float(obj)] if "pct" in key or "percent" in key else []
    if isinstance(obj, dict):
        return [x for k, v in obj.items() for x in _pct_fields(v, str(k).lower())]
    if isinstance(obj, (list, tuple)):
        return [x for v in obj for x in _pct_fields(v, key)]
    return []


def wrong_direction(text: str, evidence: dict) -> str | None:
    """A direction word in ``text`` that contradicts the measured impact, if any."""
    h = evidence.get("headline") or {}
    actual = h.get("direction")
    low = text.lower()
    for direction, words in _DIRECTION.items():
        if any(w in low for w in words) and direction != actual:
            if actual is None:
                return f"'{words[0]}...' but no impact was measured"
            return f"'{words[0]}...' but the measured impact is {actual}"
    return None


def safe_label(text: str, sources: list[str], max_len: int = 200, max_sentences: int = 1,
               must_mention: str | None = None) -> str | None:
    """Gemini text shown as a label (a rule statement, a model title): one plain line, no markup, and
    every number found in ``sources`` (the workbook's own strings). None when it fails, so the caller
    uses its deterministic wording instead."""
    line = " ".join(re.sub(r"[`*<>]", "", text or "").split()).lstrip("# ")  # markup, not file-name "_"
    if not line or len(line) > max_len:
        return None
    if len([x for x in re.split(r"(?<=[.!?])\s+", line) if x.strip()]) > max_sentences:
        return None  # a statement is one claim; more is usually the model thinking aloud
    if must_mention and must_mention.lower() not in line.lower():
        return None
    if unsupported_numbers(line, {"sources": sources}):
        return None
    return line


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
        # Say what the evidence shows (the values move with the switch), not how the model wires it: the
        # path may be a multiplier, a CHOOSE or an IF on the scenario name (audit B-17).
        switch = f" at {ev['scenario_selector']}" if ev.get("scenario_selector") else ""
        return (f"The {periods} actuals in {item} ({cell} onwards) change when the scenario switch{switch} "
                f"changes, so switching scenarios rewrites history.")
    if kind == "pattern_break":
        if ev.get("formula_after") is None:
            return f"{cell} ({item}, {periods}) uses a formula that differs from the rest of its row."
        return f"{cell} ({item}, {periods}) uses {ev.get('formula_before')} where the row's pattern gives {ev.get('formula_after')}."
    if kind == "declared_break":
        return f"{item} holds a one-time amount in {periods}."
    return f"{ev.get('title', item)}."


def fix_sentence(ev: dict) -> str:
    kind, cell, after = ev["kind"], ev["culprit"].split("!", 1)[1], ev.get("formula_after")
    if ev.get("fix_withheld"):
        return ev["fix_withheld"]
    if after is None and kind != "declared_break":
        return "There is no automatic fix: the cell needs review."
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
        direction = wrong_direction(text, ev)
        sentences = [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if s.strip()]
        if not bad and not direction and len(sentences) <= 3 and text:
            return text, "llm"
        problems = []
        if bad:
            problems.append(f"these numbers are not in the evidence: {', '.join(bad)}")
        if direction:
            problems.append(f"wrong direction: {direction}")
        if len(sentences) > 3:
            problems.append(f"{len(sentences)} sentences; at most three are allowed")
        feedback = "; ".join(problems) + ". Use only numbers exactly as they appear in the evidence."
    return fallback, "template"


MAX_NARRATED = 8  # Gemini explains the first eight findings (they arrive ranked); the rest use the template


def narrate_all(llm: LLM | None, evidences: list[dict], file_sha: str,
                deadline: float | None = None) -> list[tuple[str, str]]:
    """Explain every finding; Gemini for up to MAX_NARRATED of them, templates for the rest.

    Past ``deadline`` (a ``time.perf_counter()`` value) no new Gemini call starts: the remaining findings get
    their template sentence, so narration cannot push the audit over its time budget (audit M-6).
    """
    if not evidences:
        return []
    asked = 0
    plan: list[LLM | None] = []
    for ev in evidences:
        use = llm if llm is not None and ev.get("severity") != "info" and asked < MAX_NARRATED else None
        asked += use is not None
        plan.append(use)
    with ThreadPoolExecutor(max_workers=min(4, len(evidences))) as pool:
        def one(pair):
            use, ev = pair
            if use is not None and deadline is not None and time.perf_counter() > deadline:
                use = None
            return narrate_one(use, ev, file_sha)

        return list(pool.map(one, zip(plan, evidences)))


def evidence_json(ev: dict) -> str:
    return json.dumps(ev, ensure_ascii=False, sort_keys=True)
