"""Stage 9: no number reaches the reader unless the engine produced it (§0.1 rule 1, §8.9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from abattoir.config import Settings
from abattoir.llm import LLM, LLMResult
from abattoir.narrate import Narration, narrate_one, template, unsupported_numbers

EVIDENCE = {
    "kind": "short_range", "culprit": "Revenue!F16", "line_item": "Total Revenue", "periods": "Q1 2026–Q4 2027",
    "formula_before": "=SUM(F11:F13)", "formula_after": "=SUM(F11:F15)", "missing_rows": [14, 15],
    "missing_labels": ["API Add-on revenue", "Services revenue"], "saved_scenario": "Base", "severity": "high",
    "headline": {"metric": "Revenue", "period": "FY2026", "scenario": "Base", "current": 1493850.24,
                 "corrected": 1973663.41, "delta": -479813.17, "delta_pct": -0.24311, "direction": "understated",
                 "current_display": "$1,493,850", "corrected_display": "$1,973,663",
                 "abs_delta_display": "$479,813", "abs_pct_display": "24.3%"},
}


@pytest.mark.parametrize("text", [
    "Revenue for FY2026 is understated by $479,813 (24.3%).",
    "It is off by $480k, about 24%.",                 # coarser rounding of an evidence number is fine
    "Revenue is $1.49M instead of $1.97M.",
    "=SUM(F11:F13) leaves out rows 14 and 15 in Q1 2026.",
])
def test_numbers_from_the_evidence_pass(text):
    assert unsupported_numbers(text, EVIDENCE) == []


@pytest.mark.parametrize("text, bad", [
    ("Revenue is understated by $500,000.", "$500,000"),
    ("That is a 31% shortfall.", "31%"),
    ("Revenue is $1.52M lower than it should be.", "$1.52M"),
    ("It affects 3 lines.", "3"),
])
def test_invented_numbers_are_caught(text, bad):
    assert bad in unsupported_numbers(text, EVIDENCE)


@pytest.mark.parametrize("text, bad", [
    ("Revenue is short by US$9.9M.", "$9.9M"),          # currency codes glued to the number (B-2)
    ("Revenue is short by USD12.5M.", "$12.5M"),
    ("Revenue is short by EUR 5m.", "$5m"),
    ("The total moved by +$479,813.", "+$479,813"),       # the delta is negative: a + sign is wrong
    ("Revenue is short by 3 million.", "3 million"),
])
def test_disguised_or_mis_signed_numbers_are_caught(text, bad):
    assert bad in unsupported_numbers(text, EVIDENCE)


def test_correct_signs_and_currency_codes_pass():
    assert unsupported_numbers("The total moved by -$479,813, or US$480k.", EVIDENCE) == []
    assert unsupported_numbers("Revenue is short by $0.48 million.", EVIDENCE) == []


def test_direction_words_must_match_the_impact():
    from abattoir.narrate import wrong_direction

    assert wrong_direction("Revenue is understated by $479,813.", EVIDENCE) is None
    assert "understated" in wrong_direction("Revenue is overstated by $479,813.", EVIDENCE)
    assert wrong_direction("Revenue is too high.", {"kind": "x"}) is not None


def test_cell_references_are_not_numbers():
    assert unsupported_numbers("Cells F16 to M16 and FY2027 rows.", EVIDENCE) == []


def test_template_uses_only_evidence_numbers():
    text = template(EVIDENCE)
    assert "$479,813" in text and "understated" in text
    assert unsupported_numbers(text, EVIDENCE) == []


class ScriptedLLM(LLM):
    """An LLM whose replies are scripted; nothing leaves the machine."""

    def __init__(self, tmp: Path, replies: list[str]):
        super().__init__(Settings(gemini_api_key="test", data_dir=tmp), cache_dir=tmp)
        self.replies = list(replies)
        self.prompts: list[str] = []

    def _call(self, contents, schema):
        self.prompts.append(contents)
        return LLMResult(data=Narration(explanation=self.replies.pop(0)), model="scripted")


def test_bad_numbers_are_sent_back_once_then_accepted(tmp_path):
    llm = ScriptedLLM(tmp_path, ["Revenue is short by $512,000.",
                                 "Revenue for FY2026 is understated by $479,813 (24.3%)."])
    text, source = narrate_one(llm, EVIDENCE, "sha")
    assert source == "llm" and "$479,813" in text
    assert "$512,000" in llm.prompts[1]  # the regeneration names the offending number


def test_two_bad_answers_fall_back_to_the_template(tmp_path):
    llm = ScriptedLLM(tmp_path, ["Short by $512,000.", "Short by $9 million."])
    text, source = narrate_one(llm, EVIDENCE, "sha")
    assert source == "template" and text == template(EVIDENCE)


def test_more_than_three_sentences_is_rejected(tmp_path):
    long = "One. Two. Three. Four."
    llm = ScriptedLLM(tmp_path, [long, long])
    assert narrate_one(llm, EVIDENCE, "sha")[1] == "template"


def test_no_llm_uses_the_template():
    assert narrate_one(None, EVIDENCE, "sha") == (template(EVIDENCE), "template")


def test_gemini_labels_are_one_plain_line_with_workbook_numbers_only():
    from abattoir.narrate import safe_label

    sources = ["Helio Cloud model", "Q1 2026", "Revenue"]
    assert safe_label("**Helio** Cloud\nmodel", sources) == "Helio Cloud model"
    assert safe_label("Revenue grows 40% a year", sources) is None  # 40% is not in the workbook
    assert safe_label("Revenue from Q1 2026", sources) == "Revenue from Q1 2026"
    assert safe_label("x" * 300, sources) is None
    assert safe_label("helio_model.xlsx", sources) == "helio_model.xlsx"


def test_gemini_statements_that_think_aloud_are_replaced():
    from abattoir.narrate import safe_label

    rambling = ("EBITDA Margin % stays between 0% and 100% or can be negative, but let's check. "
                "Wait, EBITDA margin can be negative.")
    assert safe_label(rambling, ["0% 100%"], must_mention="EBITDA Margin %") is None
    assert safe_label("Gross Profit is never negative.", [], must_mention="Revenue") is None


# --------------------------------------------------------------------------- final review M-9


EV = {"culprit": "Revenue!F16", "cells": ["Revenue!F16"], "row": 16,
      "headline": {"delta": -520_000.0, "delta_pct": -9.8, "direction": "understated"}}


def test_a_rounded_figure_must_be_close_to_the_evidence():
    from abattoir.narrate import unsupported_numbers

    assert unsupported_numbers("Revenue is understated by $1M.", EV) == ["$1M"]
    assert unsupported_numbers("Revenue is understated by $0.5M.", EV) == []  # 4% off: ordinary rounding
    assert unsupported_numbers("Revenue is understated by $520k.", EV) == []


def test_a_percentage_cannot_borrow_a_row_number():
    from abattoir.narrate import unsupported_numbers

    assert unsupported_numbers("EBITDA is 16% too low.", EV) == ["16%"]
    assert unsupported_numbers("Revenue is 9.8% too low.", EV) == []


def test_amounts_in_words_are_refused():
    from abattoir.narrate import unsupported_numbers

    assert unsupported_numbers("Revenue is short by half a million dollars.", EV)
    assert unsupported_numbers("about five hundred thousand", EV)


def test_synonyms_for_the_wrong_direction_are_caught():
    from abattoir.narrate import wrong_direction

    assert wrong_direction("The error inflates revenue.", EV)
    assert wrong_direction("Revenue is underestimated.", EV) is None
