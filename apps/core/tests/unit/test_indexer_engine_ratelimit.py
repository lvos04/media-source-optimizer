"""Limiter per indexer (dreigingsmodel 4.18): nooit meer verzoeken dan de limiet, ook gelijktijdig."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.ratelimit import IndexerLimiter, RateSpec


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.wall = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def advance(self, seconds: float) -> None:
        self.t += seconds
        self.wall += timedelta(seconds=seconds)


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def limiter(clock: Clock) -> IndexerLimiter:
    return IndexerLimiter(clock=lambda: clock.t, now=lambda: clock.wall)


def take(limiter: IndexerLimiter, spec: RateSpec, source: str = "direct:a", host: str = "a.example") -> str:
    try:
        limiter.acquire(source, host, spec)
    except EngineError as exc:
        return exc.status
    limiter.release(host)
    return "ok"


def test_limiet_per_minuut_met_schuivend_venster(limiter: IndexerLimiter, clock: Clock) -> None:
    spec = RateSpec(per_minute=3)
    assert [take(limiter, spec) for _ in range(5)] == ["ok", "ok", "ok", "rate_limited", "rate_limited"]
    with pytest.raises(EngineError) as caught:
        limiter.acquire("direct:a", "a.example", spec)
    assert caught.value.error.retry_after_s == pytest.approx(60)
    assert take(limiter, spec, source="direct:b") == "ok", "limieten gelden per indexer"
    clock.advance(61)
    assert take(limiter, spec) == "ok"


def test_dagquotum_met_hersteltijd_en_nieuwe_dag(limiter: IndexerLimiter, clock: Clock) -> None:
    spec = RateSpec(per_minute=1000, daily_quota=2)
    assert [take(limiter, spec) for _ in range(3)] == ["ok", "ok", "quota_exhausted"]
    with pytest.raises(EngineError) as caught:
        limiter.acquire("direct:a", "a.example", spec)
    assert caught.value.error.retry_after_s == pytest.approx(12 * 3600)
    clock.advance(12 * 3600 + 1)
    assert take(limiter, spec) == "ok"


def test_minimale_tussentijd(limiter: IndexerLimiter, clock: Clock) -> None:
    spec = RateSpec(min_interval_s=2.0)
    assert take(limiter, spec) == "ok" and take(limiter, spec) == "rate_limited"
    clock.advance(2.0)
    assert take(limiter, spec) == "ok"


def test_gelijktijdigheid_per_host_en_globaal_geeft_backoff_zonder_wachtrij(clock: Clock) -> None:
    limiter = IndexerLimiter(clock=lambda: clock.t, now=lambda: clock.wall, global_max=3)
    spec = RateSpec(per_minute=1000, per_host=2)
    limiter.acquire("direct:a", "a.example", spec)
    limiter.acquire("direct:a", "a.example", spec)
    with pytest.raises(EngineError) as caught:
        limiter.acquire("direct:a", "a.example", spec)
    assert caught.value.status == "backoff"
    limiter.acquire("direct:b", "b.example", spec)
    with pytest.raises(EngineError) as caught:
        limiter.acquire("direct:c", "c.example", spec)
    assert caught.value.status == "backoff" and limiter.usage()["in_flight"] == 3
    limiter.release("a.example")
    limiter.acquire("direct:c", "c.example", spec)
    assert limiter.usage()["sources"]["direct:a"]["last_minute"] == 2, "een geweigerd verzoek telt niet mee"


def test_retry_after_van_de_bron_houdt_alles_tegen(limiter: IndexerLimiter, clock: Clock) -> None:
    spec = RateSpec()
    limiter.penalize("direct:a", 120)
    limiter.penalize("direct:a", 30)  # een kortere wachttijd verkort de langere niet
    limiter.penalize("direct:a", None)
    assert take(limiter, spec) == "rate_limited" and limiter.usage()["sources"] == {}
    clock.advance(119)
    assert take(limiter, spec) == "rate_limited"
    clock.advance(2)
    assert take(limiter, spec) == "ok"


def test_nooit_meer_dan_de_limiet_met_gelijktijdige_aanvragers(limiter: IndexerLimiter) -> None:
    spec = RateSpec(per_minute=25, per_host=1000)
    wins: list[int] = []

    def worker() -> None:
        for _ in range(50):
            if take(limiter, spec) == "ok":
                wins.append(1)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 25


def test_ongeldige_limieten_worden_geweigerd() -> None:
    for kw in ({"per_minute": 0}, {"daily_quota": -1}, {"min_interval_s": -1.0}, {"per_host": 0}):
        with pytest.raises(ValueError):
            RateSpec(**kw)
