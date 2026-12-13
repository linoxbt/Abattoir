"""Gemini client for stages 3, 4 and 9 (spec §8.10, D-003).

* Structured output only: every call names a Pydantic schema and the reply is validated against it.
* A hard timeout per call. The primary model gets one retry on a quick 429/5xx; a timeout or a second
  failure moves to the fallback model, and the rest of that audit stays on the fallback (the primary
  was measured at 9-50 s per call under load, so one slow call must not cost the audit three times).
* Every validated reply is cached on disk, keyed by (file SHA-256, stage, prompt name and version, the
  exact prompt text). A repeat audit of the same file is instant and identical; the report says which
  answers came from the cache. The model is recorded in the entry, not the key, so a cached fallback
  answer is reused rather than re-asking the slow primary.
* No key, or every attempt failed: the caller gets ``data=None`` and uses its deterministic fallback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from abattoir.config import Settings
from abattoir.limits import DailyBudget

log = logging.getLogger("abattoir.llm")
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
REPO_DATA = Path(__file__).resolve().parent.parent / "data"
TIMEOUT_S = 30
# Gemini refuses a request deadline under 10 s with HTTP 400 ("Minimum allowed deadline is 10s"), so no
# call starts with less time than this left before the audit's stop time, and none is sent a shorter one.
MIN_DEADLINE_S = 10.0
MIN_CALL_S = MIN_DEADLINE_S
RETRYABLE = {429, 500, 502, 503}  # quick refusals; a 504 means the deadline already passed: do not repeat it

# One process-wide cap on network calls to Gemini per UTC day (cache hits are free), so a flood of
# uploads cannot run up an unbounded bill: past it, audits use their deterministic fallbacks.
_budget: DailyBudget | None = None
_budget_lock = threading.Lock()


def daily_budget(settings: Settings) -> DailyBudget:
    global _budget
    with _budget_lock:
        if _budget is None or _budget.limit != settings.llm_daily_calls:
            _budget = DailyBudget(settings.llm_daily_calls)
        return _budget


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    text: str


def load_prompt(name: str) -> Prompt:
    raw = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    m = re.search(r"prompt_version:\s*([\w.-]+)", raw)
    if not m:
        raise ValueError(f"prompts/{name}.md has no prompt_version header")
    body = re.sub(r"^<!--.*?-->\s*", "", raw, count=1, flags=re.S)
    return Prompt(name=name, version=m.group(1), text=body.strip())


@dataclass
class LLMResult:
    data: Any = None  # a validated instance of the requested schema, or None
    model: str | None = None
    cached: bool = False
    error: str | None = None
    seconds: float = 0.0
    fallback_reason: str | None = None  # why an earlier model was skipped or failed, when one was


@dataclass
class CallRecord:
    stage: str
    prompt: str
    model: str | None
    cached: bool
    seconds: float
    error: str | None = None
    fallback_reason: str | None = None
    key: str = ""  # the cache key: the same request has the same key in every run


_STAGE_ORDER = {"map": 0, "rules": 1, "narrate": 2}


def _cache_dir(settings: Settings) -> Path:
    for base in (settings.data_dir, REPO_DATA):
        d = base / "llm_cache"
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / f".write-test-{uuid.uuid4().hex}"
            probe.write_text("ok")
            probe.unlink()
            return d
        except OSError:
            continue
    raise OSError("no writable directory for the LLM cache")


class LLM:
    def __init__(self, settings: Settings, cache_dir: Path | None = None):
        self.settings = settings
        self.enabled = bool(settings.gemini_api_key)
        self.models = [m for m in (settings.gemini_model, settings.gemini_fallback_model) if m]
        self.cache_dir = cache_dir or _cache_dir(settings)
        self.calls: list[CallRecord] = []
        self._lock = threading.Lock()
        self._degraded = False  # primary failed once in this audit: use the fallback from now on
        self._client = None
        # time.perf_counter() value after which no call may still be running (set by the audit per stage,
        # final review M-10): each call's timeout is cut to the time left, and none starts too close to it.
        self.stop_at: float | None = None

    def _time_left(self) -> float | None:
        return None if self.stop_at is None else self.stop_at - time.perf_counter()

    @property
    def model_label(self) -> str:
        return " → ".join(self.models) if self.enabled else "none (no GEMINI_API_KEY)"

    def _get_client(self):
        # One client per audit, created under the lock: narration runs in threads, and a client that
        # loses a creation race is garbage-collected and closes its connection mid-request.
        with self._lock:
            if self._client is None:
                from google import genai
                from google.genai import types

                self._client = genai.Client(
                    api_key=self.settings.gemini_api_key,
                    http_options=types.HttpOptions(timeout=TIMEOUT_S * 1000,
                                                   retry_options=types.HttpRetryOptions(attempts=1)))
            return self._client

    # ------------------------------------------------------------------------- public

    def generate(self, *, stage: str, prompt: str, payload: Any, schema: type[BaseModel], file_sha: str,
                 feedback: str | None = None) -> LLMResult:
        p = load_prompt(prompt)
        contents = (f"{p.text}\n\n## Input\n```json\n{json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=1)}\n```")
        if feedback:
            contents += f"\n\n## Your previous answer was rejected\n{feedback}\nReturn a corrected answer."
        key = hashlib.sha256(json.dumps([file_sha, stage, p.name, p.version,
                                         hashlib.sha256(contents.encode()).hexdigest()]).encode()).hexdigest()
        t0 = time.perf_counter()
        hit = self._read_cache(key, schema)
        if hit is not None:
            data, model = hit
            return self._record(stage, p.name, LLMResult(data=data, model=model, cached=True), t0, key)
        if not self.enabled:
            return self._record(stage, p.name, LLMResult(error="no GEMINI_API_KEY"), t0, key)
        result = self._call(contents, schema)
        if result.data is not None:
            self._write_cache(key, stage, p, result)
        return self._record(stage, p.name, result, t0, key)

    # ------------------------------------------------------------------------- internals

    def _record(self, stage: str, prompt: str, r: LLMResult, t0: float, key: str = "") -> LLMResult:
        r.seconds = round(time.perf_counter() - t0, 3)
        with self._lock:
            self.calls.append(CallRecord(stage, prompt, r.model, r.cached, r.seconds, r.error, r.fallback_reason,
                                         key))
        return r

    def _call(self, contents: str, schema: type[BaseModel]) -> LLMResult:
        from google.genai import errors, types

        config = types.GenerateContentConfig(response_mime_type="application/json",
                                             response_json_schema=schema.model_json_schema(), temperature=0.2)
        problems: list[str] = []
        for i, model in enumerate(self.models):
            primary = i == 0
            if primary and self._degraded and len(self.models) > 1:
                problems.append(f"{model}: skipped (failed earlier in this audit)")
                continue
            attempts = 2 if primary else 3
            for attempt in range(attempts):
                left = self._time_left()
                if left is not None and left < MIN_CALL_S:
                    problems.append("audit time budget reached")
                    log.warning("Gemini skipped: %s", "; ".join(problems))
                    return LLMResult(error="; ".join(problems))
                if left is not None and left < TIMEOUT_S:
                    config = config.model_copy(update={"http_options": types.HttpOptions(
                        timeout=int(max(left, MIN_DEADLINE_S) * 1000), retry_options=types.HttpRetryOptions(attempts=1))})
                if not daily_budget(self.settings).take():
                    problems.append("daily Gemini call limit reached")
                    log.warning("Gemini unavailable: %s", "; ".join(problems))
                    return LLMResult(error="; ".join(problems))
                try:
                    resp = self._get_client().models.generate_content(model=model, contents=contents, config=config)
                    return LLMResult(data=schema.model_validate_json(resp.text or ""), model=model,
                                     fallback_reason="; ".join(problems) or None)
                except errors.APIError as e:
                    problems.append(f"{model}: HTTP {e.code}")  # the code only: messages can carry request details
                    if e.code in RETRYABLE and attempt + 1 < attempts:
                        time.sleep(1.0 * (attempt + 1))
                        continue
                    break
                except (ValidationError, ValueError) as e:
                    problems.append(f"{model}: invalid JSON for the schema")
                    log.info("schema validation failed: %s", str(e)[:300])
                    if attempt + 1 < attempts:
                        continue
                    break
                except Exception as e:  # noqa: BLE001 - timeouts and transport errors from httpx
                    problems.append(f"{model}: {type(e).__name__}")
                    break  # a timeout already cost TIMEOUT_S: do not repeat it on the same model
            if primary:
                self._degraded = True
        log.warning("Gemini unavailable: %s", "; ".join(problems))
        return LLMResult(error="; ".join(problems) or "no model configured")

    def _read_cache(self, key: str, schema: type[BaseModel]):
        path = self.cache_dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            return schema.model_validate(entry["response"]), entry.get("model")
        except (OSError, ValueError, KeyError, ValidationError):
            return None  # a stale or corrupt entry is simply ignored

    def _write_cache(self, key: str, stage: str, p: Prompt, r: LLMResult) -> None:
        entry = {"stage": stage, "prompt": p.name, "prompt_version": p.version, "model": r.model,
                 "response": r.data.model_dump(mode="json")}
        tmp = self.cache_dir / f"{key}.{uuid.uuid4().hex}.tmp"  # unique: parallel writers never share one
        try:
            tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.cache_dir / f"{key}.json")
        except OSError as e:
            log.warning("could not write the LLM cache: %s", e)
            tmp.unlink(missing_ok=True)


@dataclass
class LLMUsage:
    """What the report says about the language model."""

    model: str
    calls: list[dict] = field(default_factory=list)

    @classmethod
    def of(cls, llm: LLM | None) -> "LLMUsage":
        if llm is None:
            return cls(model="none")
        # Narration runs in threads, so calls finish in any order; the report lists them in a fixed one.
        # A repeated request (a retry with feedback) keeps its place after the first by a stable sort.
        ordered = sorted(llm.calls, key=lambda c: (_STAGE_ORDER.get(c.stage, 9), c.stage))
        by_stage: dict[str, list[CallRecord]] = {}
        for c in ordered:
            by_stage.setdefault(c.stage, []).append(c)
        calls = [c for stage in by_stage.values() for c in (sorted(stage, key=lambda c: c.key)
                                                           if stage and stage[0].stage == "narrate" else stage)]
        return cls(model=llm.model_label,
                   calls=[{k: v for k, v in c.__dict__.items() if k != "key"} for c in calls])
