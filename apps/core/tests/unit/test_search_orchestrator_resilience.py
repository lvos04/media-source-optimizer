"""S6: defecte, trage en uitgeputte indexers blokkeren een zoekvraag nooit; gelijktijdigheid, zoekbudget, cache."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_search_orchestrator_support import Fake, by_id, hanging, movie, new_orchestrator, rel, score, speed_up

from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.ratelimit import IndexerLimiter, RateSpec
from mso.features.search_orchestrator import profiles
from mso.features.search_orchestrator.cache import QueryCache
from mso.features.search_orchestrator.concurrency import AdaptiveLimit
from mso.features.search_orchestrator.models import STATUSES, SourceOutcome
from mso.features.search_orchestrator.service import Orchestrator


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    speed_up(monkeypatch)


@pytest.fixture()
def orch() -> Orchestrator:
    return new_orchestrator()


@pytest.fixture()
def hang() -> Iterator[threading.Event]:
    yield from hanging()


def test_defecte_trage_en_uitgeputte_bronnen_blokkeren_nooit(orch: Orchestrator, hang) -> None:  # type: ignore[no-untyped-def]
    goed = Fake("direct:goed", [rel("De.Film.2020.1080p"), rel("De.Film.2020.720p")])
    stuk = Fake("direct:stuk", error=RuntimeError("geheim=abc123 in een onverwachte fout"))
    plat = Fake("direct:plat", error=EngineError("unavailable", "Verbinding mislukt"))
    sleutel = Fake("direct:sleutel", error=EngineError("auth_error", "Toegang geweigerd (HTTP 401)"))
    onzin = Fake("direct:onzin")
    onzin.indexer.run = lambda q: "geen lijst"  # type: ignore[assignment,return-value]
    traag = Fake("direct:traag", [rel("De.Film.2020.traag")], hang=hang)
    op = Fake("direct:op", [rel("De.Film.2020.op")], limits=RateSpec(daily_quota=1))
    orch.limiter.acquire("direct:op", "op.example", op.indexer.limits)
    orch.limiter.release("op.example")
    wacht = Fake("direct:wacht", [rel("De.Film.2020.wacht")])
    orch.limiter.acquire("direct:wacht", "wacht.example", wacht.indexer.limits)
    orch.limiter.release("wacht.example")
    orch.limiter.penalize("direct:wacht", 600)  # de bron antwoordde eerder met Retry-After
    p = profiles.get("gebalanceerd")
    start = time.monotonic()
    everyone = [f.indexer for f in (stuk, plat, sleutel, onzin, traag, op, wacht, goed)]
    out = orch.search("gebalanceerd", movie(), everyone)
    elapsed = time.monotonic() - start
    assert elapsed < p.time_budget_s + 0.3, "de zoekvraag eindigt binnen het tijdbudget"
    assert sorted(r.title for r in out.items) == ["De.Film.2020.1080p", "De.Film.2020.720p"]
    rep = by_id(out)
    assert {k.split(":")[1]: v.status for k, v in rep.items()} == {
        "goed": "ok", "stuk": "error", "plat": "unavailable", "sleutel": "auth_error", "onzin": "parse_error",
        "traag": "timeout", "op": "quota_exhausted", "wacht": "rate_limited"}
    assert all(s.status in STATUSES for s in out.sources)
    assert "abc123" not in rep["direct:stuk"].message and "RuntimeError" in rep["direct:stuk"].message
    assert op.calls == [] and wacht.calls == [], "geen verzoek naar een bron zonder quotum of in de wachtstand"
    assert rep["direct:traag"].latency_ms is not None and rep["direct:goed"].count == 2
    with pytest.raises(ValueError):
        SourceOutcome("direct:x", "X", "verzonnen_status")


def test_grens_per_indexer_is_korter_dan_het_tijdbudget(orch: Orchestrator, hang) -> None:  # type: ignore[no-untyped-def]
    traag = Fake("direct:traag", hang=hang, timeout_s=0.05)
    goed = Fake("direct:goed", [rel("De.Film.2020")], delay=0.15)
    out = orch.search("beste_kwaliteit", movie(), [traag.indexer, goed.indexer])
    rep = by_id(out)
    assert rep["direct:traag"].status == "timeout" and "grens per indexer" in rep["direct:traag"].message
    assert rep["direct:goed"].status == "ok", "na de time-out van de ene bron wacht de zoekvraag gewoon op de andere"
    assert out.budget["time_s"]["used"] < profiles.get("beste_kwaliteit").source_timeout_s


def test_alleen_kapotte_bronnen_geeft_een_leeg_antwoord_met_uitleg(orch: Orchestrator) -> None:
    fakes = [Fake(f"direct:k{i}", error=EngineError("timeout", "Time-out")) for i in range(5)]
    out = orch.search("gebalanceerd", movie(), [f.indexer for f in fakes])
    assert out.items == [] and not out.sufficient and [s.status for s in out.sources] == ["timeout"] * 5
    assert orch.cache.stats()["entries"] == 0, "een antwoord zonder één werkende bron komt niet in de cache"


def test_stroomonderbreker_en_backoff_van_s1_sluiten_een_bron_uit(orch: Orchestrator) -> None:
    stuk = Fake("direct:stuk", error=EngineError("unavailable", "Verbinding mislukt"))
    goed = Fake("direct:goed", [rel("De.Film.2020")])
    both = [stuk.indexer, goed.indexer]
    for i in range(5):
        out = orch.search("gebalanceerd", movie(limit=10 + i), both)
        assert by_id(out)["direct:stuk"].status == "unavailable" and len(out.items) == 1
    snap = orch.breakers.snapshot()["direct:stuk"]
    assert snap["state"] == "open" and 60 <= snap["open_for_s"] <= 66, "exponentiële backoff: eerste stap 1 minuut"
    out = orch.search("gebalanceerd", movie(limit=20), both)
    assert by_id(out)["direct:stuk"].status == "breaker_open" and len(stuk.calls) == 5 and len(out.items) == 1
    # een fout die de eigenaar moet oplossen wordt niet herhaald
    sleutel = Fake("direct:sleutel", error=EngineError("quota_exhausted", "Dagquotum op"))
    orch.search("gebalanceerd", movie(limit=21), [sleutel.indexer])
    out = orch.search("gebalanceerd", movie(limit=22), [sleutel.indexer])
    assert len(sleutel.calls) == 1 and "wacht op jou" in by_id(out)["direct:sleutel"].message
    # herstel: na de wachttijd één proef, bij succes weer dicht
    orch.breakers.reset("direct:stuk")
    stuk.error = None
    out = orch.search("gebalanceerd", movie(limit=23), both)
    assert by_id(out)["direct:stuk"].status == "empty"


def test_geen_herhaling_binnen_een_zoekvraag(orch: Orchestrator) -> None:
    stuk = Fake("direct:stuk", error=EngineError("unavailable", "Verbinding mislukt"))
    for key in profiles.PROFILES:
        stuk.calls.clear()
        orch.breakers.clear()
        orch.search(key, movie(origin="herstel" if key == profiles.RECOVERY else "ui"), [stuk.indexer])
        assert len(stuk.calls) == 1, key


def test_gelijktijdige_zoekopdrachten_delen_de_globale_grens() -> None:
    orch = Orchestrator(breakers=Breakers(), limiter=IndexerLimiter(), limit=AdaptiveLimit(2, 4))
    fakes = [Fake(f"direct:b{i}", [rel(f"De.Film.b{i}", size_bytes=10 + i)], delay=0.01) for i in range(4)]
    with ThreadPoolExecutor(12) as pool:
        outs = list(pool.map(lambda i: orch.search("maximale_dekking", movie(limit=50 + i),
                                                   [f.indexer for f in fakes]), range(12)))
    assert all(len(o.items) == 4 and o.sufficient is False for o in outs)
    assert all(s.status == "ok" for o in outs for s in o.sources)
    assert 1 < Fake.peak <= 4, "nooit meer uitgaande verzoeken tegelijk dan de globale grens"
    snap = orch.status()
    assert snap["concurrency"]["in_flight"] == 0 and snap["budget"]["today"] == {"searches": 12, "requests": 48,
                                                                               "trial": 0}


def test_volle_wachtrij_geeft_backoff_in_plaats_van_ophoping(hang) -> None:  # type: ignore[no-untyped-def]
    orch = Orchestrator(breakers=Breakers(), limiter=IndexerLimiter(), limit=AdaptiveLimit(1, 1, max_waiters=0))
    bezet = Fake("direct:bezet", hang=hang)
    blocker = threading.Thread(target=orch.search, args=("herstelzoekopdracht", movie(origin="herstel"),
                                                         [bezet.indexer]))
    blocker.start()
    while not bezet.calls:
        time.sleep(0.005)
    ander = Fake("direct:ander", [rel("De.Film.2020")])
    start = time.monotonic()
    out = orch.search("snelste_resultaat", movie(), [ander.indexer])
    assert time.monotonic() - start < profiles.get("snelste_resultaat").time_budget_s + 0.3
    assert by_id(out)["direct:ander"].status == "backoff" and ander.calls == []
    hang.set()
    blocker.join(5)


def test_adaptieve_gelijktijdigheid_halveert_en_telt_weer_op() -> None:
    limit = AdaptiveLimit(4, 16)
    for _ in range(3):
        limit.note(True)
    assert limit.snapshot()["limit"] == 8 and limit.snapshot()["halvings"] == 1
    for _ in range(9):
        limit.note(True)
    assert limit.snapshot()["limit"] == 4, "nooit onder het minimum"
    for _ in range(10):
        limit.note(False)
    assert limit.snapshot()["limit"] == 5
    for _ in range(200):
        limit.note(False)
    assert limit.snapshot()["limit"] == 16, "nooit boven het maximum"
    small = AdaptiveLimit(1, 2)
    assert small.acquire() and small.acquire() and not small.acquire() and not small.acquire(0.02)
    small.release()
    assert small.acquire() and small.snapshot()["refused"] == 2
    with pytest.raises(ValueError):
        AdaptiveLimit(5, 4)


def test_zoekbudget_begrenst_het_aantal_verzoeken(orch: Orchestrator) -> None:
    fakes = [Fake(f"direct:b{i:02d}") for i in range(30)]
    for key, p in profiles.PROFILES.items():
        for f in fakes:
            f.calls.clear()
        out = orch.search(key, movie(origin="herstel" if key == profiles.RECOVERY else "ui"),
                          [f.indexer for f in fakes])
        used = sum(len(f.calls) for f in fakes)
        assert used == out.budget["requests"]["used"] == min(16, p.max_requests, p.top_k + p.fallback_k), key
        assert not out.sufficient
        assert out.fallback_used == (p.top_k < min(16, p.max_requests)), "niets gevonden: terugval waar er ruimte is"


def test_identieke_zoekvraag_komt_uit_de_begrensde_cache(orch: Orchestrator) -> None:
    bron = Fake("direct:bron", [rel("De.Film.2020", download_url="https://bron.example/get?apikey=GEHEIM")])
    first = orch.search("gebalanceerd", movie(), [bron.indexer])
    again = orch.search("gebalanceerd", movie(), [bron.indexer])
    assert (first.cached, again.cached, len(bron.calls)) == (False, True, 1)
    assert again.items[0].title == "De.Film.2020" and again.items[0] is not first.items[0]
    assert "GEHEIM" not in str(again.as_dict()) and "download_url" not in again.as_dict()["items"][0]
    orch.search("gebalanceerd", movie(year=2020), [bron.indexer])      # andere vraag
    orch.search("snelste_resultaat", movie(), [bron.indexer])          # ander profiel
    assert len(bron.calls) == 3
    orch.search("herstelzoekopdracht", movie(origin="herstel"), [bron.indexer])
    orch.search("herstelzoekopdracht", movie(origin="herstel"), [bron.indexer])
    assert len(bron.calls) == 5, "herstel zoekt altijd vers"
    stats = orch.cache.stats()
    assert stats["hits"] == 1 and stats["entries"] == 3
    assert orch.status()["budget"]["per_profile"]["gebalanceerd"] == {"searches": 2, "requests": 2, "cached": 1}


def test_cache_is_begrensd_en_verloopt() -> None:
    now = [0.0]
    cache = QueryCache(max_entries=2, clock=lambda: now[0])
    cache.put("a", 1, 10)
    cache.put("b", 2, 10)
    assert cache.get("a") == 1
    cache.put("c", 3, 10)   # b is het langst niet gebruikt
    assert (cache.get("a"), cache.get("b"), cache.get("c")) == (1, None, 3) and cache.stats()["evictions"] == 1
    now[0] = 11
    assert cache.get("a") is None and cache.stats()["entries"] == 0
    cache.put("d", 4, 0)
    assert cache.get("d") is None, "levensduur 0 = niet bewaren"
    cache.put("e", 5, 10)
    assert cache.clear() >= 1 and cache.get("e") is None  # verlopen items tellen mee tot ze opgeruimd zijn
    with pytest.raises(ValueError):
        QueryCache(0)


def test_gelijktijdige_identieke_vragen_bevragen_de_bron_een_keer(orch: Orchestrator) -> None:
    bron = Fake("direct:bron", [rel("De.Film.2020")], delay=0.1)
    with ThreadPoolExecutor(6) as pool:
        outs = list(pool.map(lambda _: orch.search("gebalanceerd", movie(), [bron.indexer]), range(6)))
    assert len(bron.calls) == 1 and sorted(o.cached for o in outs) == [False] + [True] * 5
    assert all(len(o.items) == 1 for o in outs) and orch.cache.stats()["joined"] >= 1


def test_ontdubbeling_over_bronnen_houdt_de_hoogst_gerangschikte(orch: Orchestrator) -> None:
    h = "d" * 40
    a = Fake("direct:a", [rel("De.Film.2020.1080p", "torrent", infohash_v1=h, seeders=3)], protocol="torrent")
    b = Fake("direct:b", [rel("De Film 2020 1080p", "torrent", infohash_v1=h.upper(), seeders=40),
                          rel("De.Film.2020.720p", "torrent", size_bytes=500, guid="b2")], protocol="torrent")
    c = Fake("direct:c", [rel("de film 2020 720p", "torrent", size_bytes=500, guid="c1")], protocol="torrent")
    out = orch.search("gebalanceerd", movie(), [c.indexer, b.indexer, a.indexer],
                      {"direct:a": score(0.9), "direct:b": score(0.8), "direct:c": score(0.7)})
    assert len(out.items) == 2 and out.suitable == 2
    best = {r.parsed.resolution: r for r in out.items}
    assert (best[1080].source_id, best[1080].extra["also_from"], best[1080].seeders) == ("direct:a", ["direct:b"], 40)
    assert (best[720].source_id, best[720].extra["also_from"]) == ("direct:b", ["direct:c"])
    assert best[1080].extra["match_basis"] == "titel"
