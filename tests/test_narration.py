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
