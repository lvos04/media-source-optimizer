"""Limiter per indexer (architectuur §4.1 Rate Limiting, §7.3): verzoeken per minuut, dagquotum, minimale
tussentijd, gelijktijdigheid per host en globaal. Wacht nooit: geen ruimte is direct een foutklasse, zodat er
geen wachtrij ophoopt. Toestand in het proces; het dagquotum telt per UTC-dag."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from mso.features.indexer_engine.errors import MAX_RETRY_AFTER_S, EngineError

GLOBAL_CONCURRENCY = 16


@dataclass(frozen=True)
class RateSpec:
    per_minute: int = 30
    daily_quota: int = 0          # 0 = geen dagquotum
    min_interval_s: float = 0.0
    per_host: int = 2

    def __post_init__(self) -> None:
        if self.per_minute < 1 or self.daily_quota < 0 or self.min_interval_s < 0 or self.per_host < 1:
            raise ValueError("ongeldige limieten")


class IndexerLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 global_max: int = GLOBAL_CONCURRENCY) -> None:
        self._clock, self._now, self._global_max = clock, now, global_max
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._day: dict[str, tuple[date, int]] = {}
        self._blocked: dict[str, float] = {}
        self._busy: dict[str, int] = defaultdict(int)

    def acquire(self, source: str, host: str, spec: RateSpec) -> None:
        """Neem één verzoek af of weiger met ``rate_limited``, ``quota_exhausted`` of ``backoff``.
        Na een geslaagde ``acquire`` hoort precies één ``release(host)``."""
        mono, wall = self._clock(), self._now()
        with self._lock:
            until = self._blocked.get(source, 0.0)
            if until > mono:
                raise EngineError("rate_limited", "De bron vroeg om te wachten", until - mono)
            day, used = self._day.get(source, (wall.date(), 0))
            if day != wall.date():
                day, used = wall.date(), 0
            if spec.daily_quota and used >= spec.daily_quota:
                midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
                raise EngineError("quota_exhausted", "Dagquotum van de bron is op",
                                  (midnight - wall).total_seconds())
            q = self._hits[source]
            while q and q[0] <= mono - 60:
                q.popleft()
            if q and mono - q[-1] < spec.min_interval_s:
                raise EngineError("rate_limited", "Minimale tussentijd nog niet verstreken",
                                  spec.min_interval_s - (mono - q[-1]))
            if len(q) >= spec.per_minute:
                raise EngineError("rate_limited", "Limiet per minuut bereikt", q[0] + 60 - mono)
            if self._busy[host] >= spec.per_host or sum(self._busy.values()) >= self._global_max:
                raise EngineError("backoff", "Te veel gelijktijdige verzoeken")
            q.append(mono)
            self._day[source] = (day, used + 1)
            self._busy[host] += 1

    def release(self, host: str) -> None:
        with self._lock:
            if self._busy[host] > 0:
                self._busy[host] -= 1

    def penalize(self, source: str, seconds: float | None) -> None:
        """``Retry-After`` van de bron geldt als bovengrens: tot dan gaat er niets uit."""
        if seconds and seconds > 0:
            with self._lock:
                until = self._clock() + min(seconds, MAX_RETRY_AFTER_S)
                self._blocked[source] = max(self._blocked.get(source, 0.0), until)

    def usage(self) -> dict[str, Any]:
        mono, today = self._clock(), self._now().date()
        with self._lock:
            sources = {s: {"last_minute": sum(1 for t in q if t > mono - 60),
                           "today": self._day[s][1] if self._day.get(s, (None, 0))[0] == today else 0,
                           "blocked_s": round(max(0.0, self._blocked.get(s, 0.0) - mono), 1)}
                       for s, q in self._hits.items()}
            return {"sources": sources, "in_flight": sum(self._busy.values()), "global_max": self._global_max}

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._day.clear()
            self._blocked.clear()
            self._busy.clear()


LIMITER = IndexerLimiter()
