"""Adaptieve globale gelijktijdigheid (architectuur §7.3, dreigingsmodel 4.11): optellen bij rust, halveren bij
oplopende time-outs, binnen een vast minimum en maximum. De grens per host bewaakt de limiter van S1.

Wachten op een plek kan alleen kort en met een maximum aantal wachtenden: vol betekent meteen ``False`` (de bron
krijgt ``backoff``), zodat er geen wachtrij ophoopt.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

from mso.features.indexer_engine.ratelimit import GLOBAL_CONCURRENCY

MIN_LIMIT = 4
WINDOW = 10          # laatste uitkomsten waarover time-outs worden geteld
TIMEOUTS_TO_HALVE = 3
MAX_WAITERS = 32


class AdaptiveLimit:
    def __init__(self, minimum: int = MIN_LIMIT, maximum: int = GLOBAL_CONCURRENCY,
                 max_waiters: int = MAX_WAITERS) -> None:
        if not 1 <= minimum <= maximum:
            raise ValueError("ongeldige grenzen")
        self.minimum, self.maximum, self.max_waiters = minimum, maximum, max_waiters
        self._limit = maximum
        self._busy = self._waiters = self._calm = 0
        self._recent: deque[bool] = deque(maxlen=WINDOW)
        self._cond = threading.Condition()
        self.halvings = self.refused = 0

    def acquire(self, timeout: float = 0.0) -> bool:
        with self._cond:
            if self._busy < self._limit:
                self._busy += 1
                return True
            if timeout <= 0 or self._waiters >= self.max_waiters:
                self.refused += 1
                return False
            self._waiters += 1
            try:
                ok = self._cond.wait_for(lambda: self._busy < self._limit, timeout)
            finally:
                self._waiters -= 1
            if ok:
                self._busy += 1
            else:
                self.refused += 1
            return ok

    def release(self) -> None:
        with self._cond:
            self._busy = max(0, self._busy - 1)
            self._cond.notify()

    def note(self, timed_out: bool) -> None:
        """Uitkomst van één verzoek: drie time-outs in de laatste tien halveren de grens, tien rustige achter
        elkaar tellen er één bij."""
        with self._cond:
            self._recent.append(timed_out)
            if timed_out:
                self._calm = 0
                if sum(self._recent) >= TIMEOUTS_TO_HALVE and self._limit > self.minimum:
                    self._limit = max(self.minimum, self._limit // 2)
                    self._recent.clear()
                    self.halvings += 1
                return
            self._calm += 1
            if self._calm >= WINDOW and self._limit < self.maximum:
                self._limit, self._calm = self._limit + 1, 0
                self._cond.notify()

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {"limit": self._limit, "min": self.minimum, "max": self.maximum, "in_flight": self._busy,
                    "waiting": self._waiters, "halvings": self.halvings, "refused": self.refused}
