"""Stroomonderbreker en herhalingen (dreigingsmodel 4.17, architectuur §7.3)."""

from __future__ import annotations

import pytest

from mso.features.indexer_engine.breaker import BreakerConfig, Breakers, backoff_s
from mso.features.indexer_engine.errors import EngineError

SRC = "direct:a"


class Clock:
    t = 0.0


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def breakers(clock: Clock) -> Breakers:
    return Breakers(clock=lambda: clock.t)


def allowed(breakers: Breakers, source: str = SRC) -> bool:
    try:
        breakers.check(source)
    except EngineError as exc:
        assert exc.status == "breaker_open"
        return False
    return True


def test_open_na_vijf_opeenvolgende_storingen_halfopen_een_proef_dicht_bij_succes(breakers, clock) -> None:
    for status in ("timeout", "error", "unavailable", "timeout"):
        breakers.record(SRC, status)
    assert allowed(breakers) and breakers.snapshot()[SRC]["state"] == "closed"
    breakers.record(SRC, "timeout")
    snap = breakers.snapshot()[SRC]
    assert snap["state"] == "open" and snap["reason"] == "timeout" and 60 <= snap["open_for_s"] <= 66
    assert not allowed(breakers) and allowed(breakers, "direct:b"), "per bron"
    clock.t += snap["open_for_s"] + 0.1
    assert allowed(breakers), "halfopen: één proefverzoek"
    assert not allowed(breakers), "geen tweede verzoek zolang de proef loopt"
    breakers.record(SRC, "ok")
    assert allowed(breakers) and breakers.snapshot()[SRC]["state"] == "closed"


def test_mislukte_proef_verdubbelt_de_wachttijd_tot_het_maximum(breakers, clock) -> None:
    for _ in range(5):
        breakers.record(SRC, "unavailable")
    waits = []
    for _ in range(12):
        wait = breakers.snapshot()[SRC]["open_for_s"]
        waits.append(wait)
        clock.t += wait + 0.1
        assert allowed(breakers)
        breakers.record(SRC, "timeout")
    assert waits[0] < waits[1] < waits[2] and waits[1] >= 120 and waits[2] >= 240
    assert waits[-1] == 21600 and max(waits) == 21600, "begrensd op 6 uur"


def test_backoff_is_deterministisch_begrensd_en_gespreid() -> None:
    cfg = BreakerConfig()
    assert backoff_s("a", 3, cfg) == backoff_s("a", 3, cfg)
    assert all(60 * 2 ** n <= backoff_s("a", n, cfg) <= 66 * 2 ** n for n in range(8))
    assert backoff_s("a", 500, cfg) == cfg.max_s
    assert len({backoff_s(f"bron-{i}", 2, cfg) for i in range(20)}) > 10, "bronnen komen niet samen terug"


def test_retry_after_van_de_bron_gaat_voor(breakers, clock) -> None:
    for _ in range(4):
        breakers.record(SRC, "unavailable")
    breakers.record(SRC, "unavailable", retry_after_s=900)
    assert breakers.snapshot()[SRC]["open_for_s"] == 900


def test_storingsaandeel_in_het_venster_opent_ook_zonder_reeks(breakers) -> None:
    for i in range(11):  # om en om: nooit vijf op rij, wel de helft van het venster
        breakers.record(SRC, "ok" if i % 2 else "timeout")
    assert breakers.snapshot()[SRC]["state"] == "open"


def test_alleen_storingen_van_de_bron_tellen(breakers) -> None:
    for status in ("rate_limited", "parse_error", "blocked_by_policy", "too_large", "backoff", "category_error",
                   "definition_limit", "empty") * 5:
        breakers.record(SRC, status)
    assert allowed(breakers) and breakers.snapshot()[SRC]["failures"] == 0


@pytest.mark.parametrize("status", ["auth_error", "quota_exhausted", "challenge_required"])
def test_wacht_op_jou_wordt_nooit_herhaald_tot_de_eigenaar_iets_doet(breakers, clock, status) -> None:
    breakers.record(SRC, status)
    clock.t += 10 * 365 * 86400
    assert not allowed(breakers), "geen herhaling, ook niet na lange tijd"
    snap = breakers.snapshot()[SRC]
    assert snap["waits_for_owner"] and snap["reason"] == status and snap["open_for_s"] is None
    assert breakers.reset(SRC) and allowed(breakers) and not breakers.reset(SRC)


def test_altijd_falende_bron_blijft_onder_een_vaste_grens_per_uur(breakers, clock) -> None:
    """Zonder onderbreker: 3600 pogingen in een uur. Met: 5 tot de opening, daarna enkele proeven."""
    attempts = 0
    for _ in range(3600):
        if allowed(breakers):
            attempts += 1
            breakers.record(SRC, "unavailable")
        clock.t += 1
    assert attempts <= 11


def test_nalopend_verzoek_verlengt_de_wachttijd_niet(breakers) -> None:
    for _ in range(5):
        breakers.record(SRC, "timeout")
    before = breakers.snapshot()[SRC]
    breakers.record(SRC, "timeout")
    after = breakers.snapshot()[SRC]
    assert (after["opens"], after["open_for_s"]) == (before["opens"], before["open_for_s"])
