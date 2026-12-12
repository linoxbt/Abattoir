"""Rate limits and spend caps for a public, unauthenticated deployment (audit S-2).

The spec rules out accounts (§3.3 "Won't"), so abuse is bounded by limits instead:

* ``SlidingWindow`` counts events per key over a window (per client IP, or one global key).
* ``client_ip`` takes the right-most ``X-Forwarded-For`` entry. The platform proxy appends the address
  it saw, so that entry cannot be forged by the client; anything to its left can.
* ``DailyBudget`` caps fresh Gemini calls per UTC day across the process. Cached answers are free.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Mapping


class SlidingWindow:
    def __init__(self, limit: int, window_s: float, clock=time.monotonic):
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def wait(self, key: str) -> float:
        """Seconds until ``key`` may have one more event (0 when it may now); records nothing."""
        if self.limit <= 0:
            return 0.0
        now = self.clock()
        with self._lock:
            q = self._hits.get(key)
            if not q:
                return 0.0
            while q and now - q[0] >= self.window_s:
                q.popleft()
            if len(q) >= self.limit:
                return max(1.0, math.ceil(self.window_s - (now - q[0])))
            return 0.0

    def hit(self, key: str) -> float:
        """Record one event for ``key``. Returns 0 when allowed, else the seconds until it would be."""
        if self.limit <= 0:
            return 0.0
        now = self.clock()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] >= self.window_s:
                q.popleft()
            if len(q) >= self.limit:
                return max(1.0, math.ceil(self.window_s - (now - q[0])))
            q.append(now)
            if len(self._hits) > 50_000:  # forget idle keys so the table cannot grow without bound
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window_s]:
                    del self._hits[k]
            return 0.0


def client_ip(headers: Mapping[str, str] | None, fallback: str | None = None) -> str:
    if headers:
        forwarded = headers.get("x-forwarded-for")
        if forwarded:
            last = forwarded.split(",")[-1].strip()
            if last:
                return client_key(last)
    return client_key(fallback or "unknown")


def client_key(address: str) -> str:
    """The rate-limit key for an address: IPv4 as is, IPv6 by its /64 (one subscriber's whole block)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


class DailyBudget:
    def __init__(self, limit: int, today=lambda: dt.datetime.now(dt.timezone.utc).date()):
        self.limit, self.today = limit, today
        self._day = None
        self._used = 0
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            day = self.today()
            if day != self._day:
                self._day, self._used = day, 0
            if self.limit > 0 and self._used >= self.limit:
                return False
            self._used += 1
            return True

    @property
    def used(self) -> int:
        with self._lock:
            return self._used if self._day == self.today() else 0
