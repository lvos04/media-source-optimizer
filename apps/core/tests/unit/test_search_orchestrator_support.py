"""Gedeelde hulpmiddelen voor de tests van de zoekorchestrator (spoor S6): nep-indexers zonder netwerk."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.ratelimit import IndexerLimiter
from mso.features.search_orchestrator import profiles
from mso.features.search_orchestrator.concurrency import AdaptiveLimit
from mso.features.search_orchestrator.models import Indexer, SearchRequest, SourceScore
from mso.features.search_orchestrator.service import Orchestrator

SPEED = 20  # de tijdgrenzen van de profielen worden in de tests zoveel keer korter


def rel(title: str, protocol: str = "usenet", **kw: Any) -> NormalizedRelease:
    kw.setdefault("guid", f"guid-{title}")
    return NormalizedRelease(protocol=protocol, source_id="", origin="direct", title=title, **kw)


class Fake:
    """Nep-indexer: telt aanroepen, kan wachten, falen en de gelijktijdigheid meten."""

    peak = 0
    _busy = 0
    _lock = threading.Lock()

    def __init__(self, source_id: str, results: list[NormalizedRelease] | None = None, *, delay: float = 0.0,
                 error: Exception | None = None, hang: threading.Event | None = None, **kw: Any) -> None:
        self.results, self.delay, self.error, self.hang = results or [], delay, error, hang
        self.calls: list[Any] = []
        kw.setdefault("protocol", "usenet")
        self.indexer = Indexer(source_id=source_id, label=source_id.split(":")[-1].capitalize(), run=self.run, **kw)

    def run(self, query: Any) -> list[NormalizedRelease]:
        self.calls.append(query)
        with Fake._lock:
            Fake._busy += 1
            Fake.peak = max(Fake.peak, Fake._busy)
        try:
            if self.hang is not None:
                self.hang.wait(10)
            if self.delay:
                time.sleep(self.delay)
            if self.error is not None:
                raise self.error
            return deepcopy(self.results)
        finally:
            with Fake._lock:
                Fake._busy -= 1


def score(value: float, **dims: float) -> SourceScore:
    return SourceScore(score=value, dims={"uptime": value, **dims}, estimate=value, lower=value)


def movie(title: str = "De Film", **kw: Any) -> SearchRequest:
    return SearchRequest(kind="movie", titles=(title,), **kw)


def by_id(outcome: Any) -> dict[str, Any]:
    return {s.source_id: s for s in outcome.sources}


def new_orchestrator() -> Orchestrator:
    return Orchestrator(breakers=Breakers(), limiter=IndexerLimiter(), limit=AdaptiveLimit())


def speed_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Maak de tijdgrenzen van alle profielen korter, zodat de tests met echte draden snel blijven."""
    for key, p in list(profiles.PROFILES.items()):
        monkeypatch.setitem(profiles.PROFILES, key, replace(p, time_budget_s=p.time_budget_s / SPEED,
                                                            source_timeout_s=p.source_timeout_s / SPEED))
    Fake.peak = 0


def hanging() -> Iterator[threading.Event]:
    """Een sein voor een bron die blijft hangen tot de test klaar is."""
    event = threading.Event()
    yield event
    event.set()
