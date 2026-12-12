"""Fetch a workbook from a URL for the MCP ``audit_workbook`` tool, with an SSRF guard (spec §11).

Rules: https only; every address the host resolves to must be a public (global unicast) address;
at most two redirects, each re-checked; the body is streamed and cut off past the 5 MB limit.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urljoin, urlparse

import httpx

from abattoir.ingest import MAX_BYTES, TooLarge

MAX_REDIRECTS = 2
TIMEOUT_S = 20.0

Resolver = Callable[[str, int], list[str]]


class FetchRefused(Exception):
    """The URL is not allowed or could not be fetched; the message says why."""


def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchRefused(f"cannot resolve {host}: {e}") from e
    return sorted({info[4][0] for info in infos})


def check_url(url: str, resolve: Resolver = _resolve) -> str:
    """Return the host if ``url`` is an https URL whose every address is public, else raise."""
    parts = urlparse(url)
    if parts.scheme != "https":
        raise FetchRefused("only https:// URLs are accepted")
    if parts.username or parts.password:
        raise FetchRefused("URLs with credentials are not accepted")
    host = parts.hostname
    if not host:
        raise FetchRefused("the URL has no host")
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        if host.lower() in ("localhost",) or host.lower().endswith((".localhost", ".local", ".internal")):
            raise FetchRefused(f"{host} is a private host name") from None
        addresses = resolve(host, parts.port or 443)
    if not addresses:
        raise FetchRefused(f"{host} did not resolve")
    for a in addresses:
        ip = ipaddress.ip_address(a.split("%", 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise FetchRefused(f"{host} resolves to a non-public address ({ip})")
    return host


def fetch_workbook(url: str, *, resolve: Resolver = _resolve, client: httpx.Client | None = None) -> tuple[bytes, str]:
    """Download ``url`` under the rules above. Returns (bytes, file name)."""
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, follow_redirects=False)
    try:
        current = url
        for hop in range(MAX_REDIRECTS + 1):
            check_url(current, resolve)
            with client.stream("GET", current, headers={"accept": "*/*", "user-agent": "abattoir-audit/1"}) as r:
                if r.is_redirect:
                    location = r.headers.get("location")
                    if not location:
                        raise FetchRefused("redirect without a Location header")
                    if hop == MAX_REDIRECTS:
                        raise FetchRefused(f"more than {MAX_REDIRECTS} redirects")
                    current = urljoin(current, location)
                    continue
                if r.status_code != 200:
                    raise FetchRefused(f"the server answered HTTP {r.status_code}")
                declared = r.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > MAX_BYTES:
                    raise TooLarge([f"file is {int(declared) / 1e6:.1f} MB; the limit is {MAX_BYTES / 1e6:.0f} MB"])
                chunks, total = [], 0
                for chunk in r.iter_bytes():
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise TooLarge([f"file is over the {MAX_BYTES / 1e6:.0f} MB limit"])
                    chunks.append(chunk)
                name = urlparse(current).path.rsplit("/", 1)[-1] or "workbook.xlsx"
                return b"".join(chunks), name
        raise FetchRefused(f"more than {MAX_REDIRECTS} redirects")
    except httpx.HTTPError as e:
        raise FetchRefused(f"download failed: {type(e).__name__}: {e}") from e
    finally:
        if own:
            client.close()
