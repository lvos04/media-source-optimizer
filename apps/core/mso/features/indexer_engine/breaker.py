"""Stroomonderbreker per bron met exponentiële backoff (architectuur §7.3, dreigingsmodel 4.17).

dicht → open na N opeenvolgende storingen of een storingsaandeel boven de drempel → na de wachttijd halfopen
(precies één proefverzoek) → dicht bij succes. ``auth_error``, ``quota_exhausted`` en ``challenge_required``
worden niet herhaald: de bron blijft dicht voor verkeer tot de eigenaar iets doet (``reset``).
Toestand in het proces; ``snapshot`` levert de velden van de beoogde tabel ``indexer_breakers``."""

from __future__ import annotations

import threading
import time
import zlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mso.features.indexer_engine.errors import FAILURE_STATUSES, OWNER_STATUSES, EngineError


@dataclass(frozen=True)
class BreakerConfig:
    failures: int = 5          # opeenvolgende storingen
    ratio: float = 0.5         # storingsaandeel in het venster
    window: int = 20           # laatste uitkomsten
    min_samples: int = 10
    base_s: float = 60.0       # 1 minuut
    max_s: float = 21600.0     # 6 uur


@dataclass
class _State:
    state: str = "closed"
    failures: int = 0
    opens: int = 0
    open_until: float | None = None
    reason: str = ""
    probing: bool = False
    recent: deque[int] = field(default_factory=deque)


def backoff_s(source: str, opens: int, cfg: BreakerConfig) -> float:
    """basis × 2ⁿ, begrensd, met een vaste spreiding (0–10 %) per bron en stap: bronnen die samen uitvielen
    komen niet samen terug, en dezelfde invoer geeft altijd dezelfde wachttijd."""
    raw = min(cfg.max_s, cfg.base_s * 2 ** min(opens, 32))
    spread = (zlib.crc32(f"{source}:{opens}".encode()) % 1000) / 10000
    return min(cfg.max_s, raw * (1 + spread))


class Breakers:
    def __init__(self, cfg: BreakerConfig | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg, self._clock = cfg or BreakerConfig(), clock
        self._lock = threading.Lock()
        self._states: dict[str, _State] = {}

    def check(self, source: str) -> None:
        """Laat het verzoek door of weiger met ``breaker_open``. Halfopen laat precies één proef door."""
        with self._lock:
            st = self._states.get(source)
            if st is None or st.state == "closed":
                return
            if st.state == "open":
                if st.open_until is None:
                    raise EngineError("breaker_open", f"Wacht op jou ({st.reason})")
                wait = st.open_until - self._clock()
                if wait > 0:
                    raise EngineError("breaker_open", f"Stroomonderbreker open ({st.reason})", wait)
                st.state, st.probing = "half_open", True
                return
            if st.probing:
                raise EngineError("breaker_open", "Proefverzoek loopt al")
            st.probing = True

    def record(self, source: str, status: str, retry_after_s: float | None = None) -> None:
        cfg = self.cfg
        with self._lock:
            st = self._states.setdefault(source, _State())
            was_probe, st.probing = st.state == "half_open", False
            if status in OWNER_STATUSES:
                st.state, st.open_until, st.reason = "open", None, status
                return
            if status in ("ok", "empty"):
                st.failures = 0
                self._push(st, 0)
                if was_probe:
                    st.state, st.opens, st.open_until, st.reason = "closed", 0, None, ""
                    st.recent.clear()
                return
            if status not in FAILURE_STATUSES:
                return  # geen storing van de bron (limiet, beleid, onleesbaar): telt niet mee
            st.failures += 1
            self._push(st, 1)
            ratio_hit = len(st.recent) >= cfg.min_samples and sum(st.recent) / len(st.recent) >= cfg.ratio
            if st.state == "open":
                return  # nalopend verzoek van vóór het openen: wachttijd niet opnieuw verlengen
            if was_probe or st.failures >= cfg.failures or ratio_hit:
                wait = min(retry_after_s, cfg.max_s) if retry_after_s else backoff_s(source, st.opens, cfg)
                st.state, st.open_until, st.reason = "open", self._clock() + wait, status
                st.opens += 1

    def _push(self, st: _State, value: int) -> None:
        st.recent.append(value)
        while len(st.recent) > self.cfg.window:
            st.recent.popleft()

    def reset(self, source: str) -> bool:
        with self._lock:
            return self._states.pop(source, None) is not None

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = self._clock()
        with self._lock:
            return {s: {"state": st.state, "failures": st.failures, "opens": st.opens, "reason": st.reason,
                        "open_for_s": None if st.open_until is None else round(max(0.0, st.open_until - now), 1),
                        "waits_for_owner": st.state == "open" and st.open_until is None}
                    for s, st in sorted(self._states.items())}

    def clear(self) -> None:
        with self._lock:
            self._states.clear()


BREAKERS = Breakers()
