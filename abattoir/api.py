"""REST + SSE routes (spec §10). Phase 0 ships only the health check."""

from __future__ import annotations

from fastapi import APIRouter

from abattoir import __version__
from abattoir.config import engine_versions, get_settings

router = APIRouter()


@router.get("/health")
def health() -> dict:
    settings = get_settings()
    return {
        "ok": True,
        "version": __version__,
        "engine": engine_versions(),
        "model": settings.gemini_model,
        "llm_enabled": settings.gemini_api_key is not None,
    }
