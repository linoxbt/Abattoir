"""Runtime configuration, read once from the environment (spec §13)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str | None = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY") or None)
    gemini_model: str = field(default_factory=lambda: os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"))
    gemini_fallback_model: str = field(
        default_factory=lambda: os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")
    )
    seed: int = field(default_factory=lambda: _int("ABATTOIR_SEED", 4242))
    max_experiments: int = field(default_factory=lambda: _int("ABATTOIR_MAX_EXPERIMENTS", 2000))
    time_budget_s: float = field(default_factory=lambda: _float("ABATTOIR_TIME_BUDGET_S", 60.0))
    # One deadline for the whole audit (spec §5.2): later stages degrade rather than run over (audit M-6).
    audit_budget_s: float = field(default_factory=lambda: _float("ABATTOIR_AUDIT_BUDGET_S", 90.0))
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("ABATTOIR_DATA_DIR", "/data")))
    public_base_url: str | None = field(default_factory=lambda: _public_base_url())
    # More hostnames that reach this server, e.g. a front end that proxies /api and /mcp here
    # (Vercel in front of Render sends the backend's own Host header). Comma-separated.
    extra_hosts: tuple[str, ...] = field(default_factory=lambda: _extra_hosts())
    port: int = field(default_factory=lambda: _int("PORT", 8000))
    # Retention: audits (uploads included) are deleted this long after their last change; 0 keeps them.
    retention_hours: float = field(default_factory=lambda: _float("ABATTOIR_RETENTION_HOURS", 72.0))
    llm_cache_max_mb: int = field(default_factory=lambda: _int("ABATTOIR_LLM_CACHE_MAX_MB", 200))
    # Abuse limits for a public deployment without accounts (0 disables a limit).
    llm_daily_calls: int = field(default_factory=lambda: _int("ABATTOIR_LLM_DAILY_CALLS", 1500))
    audits_per_ip: int = field(default_factory=lambda: _int("ABATTOIR_AUDITS_PER_IP", 12))  # per 10 minutes
    audits_per_hour: int = field(default_factory=lambda: _int("ABATTOIR_AUDITS_PER_HOUR", 240))  # all clients
    requests_per_minute: int = field(default_factory=lambda: _int("ABATTOIR_REQUESTS_PER_MINUTE", 300))  # per IP

    @property
    def public_host(self) -> str | None:
        """Host[:port] of PUBLIC_BASE_URL, used to allow the public Host header on /mcp."""
        if not self.public_base_url:
            return None
        return urlparse(self.public_base_url).netloc or None

    @property
    def public_hosts(self) -> tuple[str, ...]:
        """Every public Host[:port] allowed on /mcp: the public URL's host first, then extra_hosts."""
        hosts = [self.public_host] if self.public_host else []
        return tuple(dict.fromkeys(hosts + list(self.extra_hosts)))


def _extra_hosts() -> tuple[str, ...]:
    raw = [h.strip() for h in os.environ.get("ABATTOIR_EXTRA_HOSTS", "").split(",")]
    raw.append(os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip())  # set by Render on web services
    raw.append(os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip())
    out: list[str] = []
    for h in raw:
        h = urlparse(h).netloc if "://" in h else h
        if h and h not in out:
            out.append(h)
    return tuple(out)


def _public_base_url() -> str | None:
    """PUBLIC_BASE_URL, else the domain Railway assigns the service: links never depend on a Host header."""
    if os.environ.get("PUBLIC_BASE_URL"):
        return os.environ["PUBLIC_BASE_URL"]
    domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
    return f"https://{domain}" if domain else None


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}


def link_base(settings: Settings, host: str | None, proto: str | None = None) -> str:
    """Base URL for links handed to clients (download URLs in API and MCP results).

    The configured public URL when there is one. Otherwise the request's own host, but only a local one:
    a forged Host header must not turn download links into links to someone else's site (audit S-8).
    """
    if settings.public_base_url:
        return settings.public_base_url.rstrip("/")
    if host and host.rsplit(":", 1)[0] in LOCAL_HOSTS:
        return f"{proto or 'http'}://{host}"
    return ""


def get_settings() -> Settings:
    return Settings()


def engine_versions() -> dict[str, str]:
    """Library versions reported by /api/health and stored in every report."""
    from importlib.metadata import PackageNotFoundError, version

    out: dict[str, str] = {}
    for pkg in ("formulas", "openpyxl", "networkx", "numpy", "pydantic", "google-genai", "mcp", "fastapi"):
        try:
            out[pkg] = version(pkg)
        except PackageNotFoundError:
            out[pkg] = "missing"
    return out
