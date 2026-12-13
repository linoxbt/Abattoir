"""The Gemini client and mapper, offline: cache, fallback order and map validation."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from abattoir.config import Settings
from abattoir.graph import build_graph
from abattoir.ingest import load_workbook
from abattoir.layout import detect_layout
from abattoir.llm import LLM, LLMResult, load_prompt
from abattoir.llm_mapper import LLMModelMap, MapRow, llm_map, summarize, validate
from abattoir.engine import CompiledEngine

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo" / "helio_model.xlsx"


class Tiny(BaseModel):
    answer: str


class Scripted(LLM):
    def __init__(self, tmp: Path, replies: list):
        super().__init__(Settings(gemini_api_key="test", data_dir=tmp), cache_dir=tmp)
        self.replies = list(replies)
        self.n = 0

    def _call(self, contents, schema):
        self.n += 1
        r = self.replies.pop(0)
        return r if isinstance(r, LLMResult) else LLMResult(data=r, model="scripted")


def test_prompts_are_versioned():
    for name in ("mapper", "rules", "narrate"):
        assert load_prompt(name).version


def test_replies_are_cached_and_reused(tmp_path):
    llm = Scripted(tmp_path, [Tiny(answer="yes"), Tiny(answer="other")])
    a = llm.generate(stage="t", prompt="narrate", payload={"x": 1}, schema=Tiny, file_sha="s")
    b = llm.generate(stage="t", prompt="narrate", payload={"x": 1}, schema=Tiny, file_sha="s")
    assert a.data == b.data and not a.cached and b.cached and llm.n == 1
    c = llm.generate(stage="t", prompt="narrate", payload={"x": 1}, schema=Tiny, file_sha="other-file")
    assert not c.cached and c.data.answer == "other" and llm.n == 2  # another file is another key


def test_without_a_key_nothing_is_called(tmp_path):
    llm = LLM(Settings(gemini_api_key=None, data_dir=tmp_path), cache_dir=tmp_path)
    r = llm.generate(stage="t", prompt="narrate", payload={}, schema=Tiny, file_sha="s")
    assert r.data is None and "GEMINI_API_KEY" in r.error


def _demo():
    book = load_workbook(DEMO)
    graph = build_graph(book)
    layout = detect_layout(book, graph)
    return book, graph, layout, CompiledEngine(book, graph).baseline


def test_summary_sends_structure_not_values():
    book, graph, layout, _ = _demo()
    s = summarize(book, layout)
    text = str(s)
    assert "Revenue!16" in text and "Total Revenue" in text
    assert "54206" not in text  # B2's pasted value is never sent


def test_validation_rejects_a_fake_total():
    book, graph, layout, baseline = _demo()
    m = LLMModelMap(title="t", rows=[MapRow(row="P&L!8", kind="total", unit="currency", children=["P&L!6", "P&L!7"])])
    errors = validate(m, book, graph, layout, baseline)
    assert any("never equals the sum" in e for e in errors)
    good = LLMModelMap(title="t", rows=[MapRow(row="Revenue!16", kind="total", unit="currency",
                                               children=[f"Revenue!{r}" for r in range(11, 16)])])
    assert validate(good, book, graph, layout, baseline) == []  # B1's total adds up in the actual quarters


def test_invalid_map_twice_falls_back_to_heuristic(tmp_path):
    book, graph, layout, baseline = _demo()
    bad = LLMModelMap(title="t", rows=[MapRow(row="Nowhere!3", kind="revenue", unit="currency")])
    llm = Scripted(tmp_path, [bad, bad])
    mm, notes = llm_map(llm, book, graph, layout, baseline)
    assert mm.source == "heuristic" and llm.n == 2 and "failed validation twice" in notes[0]


def test_gemini_unavailable_falls_back_to_heuristic(tmp_path):
    book, graph, layout, baseline = _demo()
    llm = Scripted(tmp_path, [LLMResult(error="HTTP 503")])
    mm, notes = llm_map(llm, book, graph, layout, baseline)
    assert mm.source == "heuristic" and "unavailable" in notes[0]


def test_no_gemini_call_gets_a_deadline_under_ten_seconds(tmp_path, monkeypatch):
    # Gemini answers HTTP 400 "Minimum allowed deadline is 10s" to a shorter request deadline. On a slow
    # host the fallback model used to start with ~6 s left and be refused every time (live, 13 Dec).
    import time
    from types import SimpleNamespace

    sent: list[int | None] = []

    def generate_content(*, model, contents, config):
        sent.append(getattr(config.http_options, "timeout", None) if config.http_options else None)
        return SimpleNamespace(text='{"answer": "ok"}')

    llm = LLM(Settings(gemini_api_key="test", data_dir=tmp_path), cache_dir=tmp_path)
    monkeypatch.setattr(llm, "_get_client", lambda: SimpleNamespace(models=SimpleNamespace(
        generate_content=generate_content)))

    llm.stop_at = time.perf_counter() + 7  # too little time for any call: skip it, do not send it short
    r = llm._call("prompt", Tiny)
    assert r.data is None and "time budget" in r.error and sent == []

    llm.stop_at = time.perf_counter() + 10.5  # just enough: the deadline sent is never below 10 s
    r = llm._call("prompt", Tiny)
    assert r.data == Tiny(answer="ok") and sent and all(t is None or t >= 10_000 for t in sent)
