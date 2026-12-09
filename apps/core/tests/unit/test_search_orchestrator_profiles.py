"""S6: de zeven zoekprofielen en de dynamische bronkeuze op de S5-scores."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from test_search_orchestrator_support import Fake, by_id, hanging, movie, new_orchestrator, rel, score, speed_up

from mso.features.indexer_engine.ratelimit import IndexerLimiter, RateSpec
from mso.features.scoring.settings import DEFAULT_WEIGHTS
from mso.features.search_orchestrator import planner, profiles
from mso.features.search_orchestrator.models import SearchRequest, SourceScore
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


SEVEN = ["snelste_resultaat", "beste_kwaliteit", "maximale_dekking", "laagste_kosten", "minimaal_api_verbruik",
         "gebalanceerd", "herstelzoekopdracht"]


def ids(plan: planner.Plan, name: str) -> list[str]:
    return [p.indexer.source_id for n, items in plan.rounds if n == name for p in items]


def test_precies_de_zeven_profielen() -> None:
    assert list(profiles.PROFILES) == SEVEN
    for p in profiles.PROFILES.values():
        assert p.label and p.purpose and 1 <= p.top_k <= planner.MAX_SOURCES and p.fanout >= 1
        assert p.source_timeout_s <= p.time_budget_s and p.max_requests >= p.top_k and p.min_results >= 1
    with pytest.raises(KeyError):
        profiles.get("bestaat_niet")


@pytest.mark.parametrize("key", SEVEN)
def test_elk_profiel_zoekt_binnen_zijn_eigen_budget(orch: Orchestrator, key: str) -> None:
    fakes = [Fake(f"direct:b{i}", [rel(f"De.Film.2020.1080p.b{i}", size_bytes=1000 + i)]) for i in range(4)]
    req = movie(origin="herstel" if key == profiles.RECOVERY else "ui")
    out = orch.search(key, req, [f.indexer for f in fakes], {f.indexer.source_id: score(0.8) for f in fakes})
    p = profiles.get(key)
    assert out.profile == key and out.items and out.decision_owner == "mediaguard"
    # bij vroeg stoppen kan een al verstuurd verzoek nog onderweg zijn: verstuurd telt, niet aangekomen
    assert out.budget["requests"]["limit"] == p.max_requests
    assert sum(len(f.calls) for f in fakes) <= out.budget["requests"]["used"]
    assert out.budget["time_s"]["limit"] == p.time_budget_s and out.budget["time_s"]["used"] <= p.time_budget_s
    assert 1 <= out.budget["requests"]["used"] <= p.max_requests
    assert all(s.status in ("ok", "not_started", "not_awaited") for s in out.sources)
    assert orch.status()["budget"]["per_profile"][key]["searches"] == 1


def test_prioriteit_volgt_de_nadruk_van_het_profiel() -> None:
    scores = {"direct:snel": score(0.7, latency=0.95, cost=0.2, result_quality=0.5),
              "direct:goed": score(0.7, latency=0.3, cost=0.2, result_quality=0.98),
              "direct:gratis": score(0.7, latency=0.3, cost=1.0, result_quality=0.5)}
    fakes = [Fake(sid).indexer for sid in scores]

    def first(key: str) -> str:
        return ids(planner.plan(profiles.get(key), movie(), fakes, scores, DEFAULT_WEIGHTS), planner.FIRST)[0]

    assert first("snelste_resultaat") == "direct:snel"
    assert first("beste_kwaliteit") == "direct:goed"
    assert first("laagste_kosten") == "direct:gratis"


def test_score_per_doelgroep_vastgezet_eerst_en_ongemeten_achteraan() -> None:
    scores = {"direct:a": score(0.9), "direct:b": score(0.5), "direct:vast": SourceScore(0.2, {"uptime": 0.2},
                                                                                        pinned=True)}
    fakes = [Fake(sid).indexer for sid in ("direct:nieuw", "direct:b", "direct:a", "direct:vast")]
    plan = planner.plan(profiles.get("gebalanceerd"), movie(), fakes, scores, DEFAULT_WEIGHTS)
    assert ids(plan, planner.FIRST) == ["direct:vast", "direct:a", "direct:b", "direct:nieuw"]
    assert plan.rounds[0][1][-1].priority is None, "geen metingen is geen score van 0"


def test_bronnen_per_zoekvraag_groeien_niet_mee() -> None:
    fakes = [Fake(f"direct:n{i:02d}").indexer for i in range(60)]
    scores = {f.source_id: score(0.5 + i / 200) for i, f in enumerate(fakes)}
    for key in SEVEN:
        p = profiles.get(key)
        req = movie(origin="herstel" if key == profiles.RECOVERY else "ui")
        plan = planner.plan(p, req, fakes, scores, DEFAULT_WEIGHTS)
        chosen = [x for _, items in plan.rounds for x in items]
        assert len(chosen) <= min(planner.MAX_SOURCES, p.max_requests), key
        assert len(ids(plan, planner.FIRST)) == min(p.top_k, planner.MAX_SOURCES), key
        assert len(chosen) + len(plan.not_selected) == 60
    best = ids(planner.plan(profiles.get("gebalanceerd"), movie(), fakes, scores, DEFAULT_WEIGHTS), planner.FIRST)
    assert best[0] == "direct:n59" and len(best) == 8


def test_snelste_resultaat_stopt_bij_de_eerste_vondst(orch: Orchestrator, hang) -> None:  # type: ignore[no-untyped-def]
    snel = Fake("direct:snel", [rel("De.Film.2020")])
    traag = Fake("direct:traag", [rel("De.Film.2020.traag")], hang=hang)
    out = orch.search("snelste_resultaat", movie(), [snel.indexer, traag.indexer])
    assert [r.source_id for r in out.items] == ["direct:snel"] and out.sufficient
    assert by_id(out)["direct:traag"].status == "not_awaited"
    assert out.budget["time_s"]["used"] < profiles.get("snelste_resultaat").source_timeout_s


def test_beste_kwaliteit_wacht_alles_af_en_zet_de_hoogste_resolutie_voorop(orch: Orchestrator) -> None:
    a = Fake("direct:a", [rel("De.Film.2020.720p.WEB")])
    b = Fake("direct:b", [rel("De.Film.2020.2160p.BluRay"), rel("De.Film.2020.1080p.BluRay")], delay=0.05)
    out = orch.search("beste_kwaliteit", movie(), [a.indexer, b.indexer])
    assert [r.parsed.resolution for r in out.items] == [2160, 1080, 720]
    assert not out.sufficient, "drie is minder dan de vijf die dit profiel wil: dat staat eerlijk in de uitslag"


def test_maximale_dekking_bevraagt_breed_en_verkent_proefbronnen(orch: Orchestrator) -> None:
    fakes = [Fake(f"direct:b{i}", [rel(f"De.Film.2020.b{i}")]) for i in range(12)]
    proef = [Fake(f"direct:proef{i}", [rel(f"De.Film.2020.proef{i}")]) for i in range(3)]
    scores = {f.indexer.source_id: score(0.8) for f in fakes}
    scores["direct:proef0"] = SourceScore(0.6, {"uptime": 0.6}, estimate=0.6, lower=0.5, in_trial=True)
    scores["direct:proef1"] = SourceScore(0.6, {"uptime": 0.6}, estimate=0.9, lower=0.2, in_trial=True)  # breedst
    scores["direct:proef2"] = SourceScore(0.6, {"uptime": 0.6}, estimate=0.6, lower=0.55, in_trial=True)
    everyone = [f.indexer for f in (*fakes, *proef)]
    cfg = {"trial_max_per_day": 1, "trial_traffic_pct": 50}
    # zonder verkeer is er nog geen proefbudget: geen enkele proefbron
    out = orch.search("maximale_dekking", movie("De Film"), everyone, scores, trial_cfg=cfg)
    assert len(out.items) == 12 and not any(len(p.calls) for p in proef)
    orch.search("maximale_dekking", movie("De Film", limit=99), everyone, scores, trial_cfg=cfg)
    assert not any(len(p.calls) for p in proef), "hooguit de helft van het verkeer: na één zoekvraag nog niets"
    out = orch.search("maximale_dekking", movie("De Film", year=2020), everyone, scores, trial_cfg=cfg)
    assert [len(p.calls) for p in proef] == [0, 1, 0], "de proefbron met het breedste interval, en maar één"
    assert by_id(out)["direct:proef1"].round == planner.EXPLORE and len(out.items) == 13
    out = orch.search("maximale_dekking", movie("De Film", year=2021), everyone, scores, trial_cfg=cfg)
    assert [len(p.calls) for p in proef] == [0, 1, 0], "het dagmaximum voor proefbronnen is bereikt"
    # een profiel zonder verkenning raakt proefbronnen nooit
    orch.search("beste_kwaliteit", movie(), everyone, scores, trial_cfg={**cfg, "trial_max_per_day": 99})
    assert [len(p.calls) for p in proef] == [0, 1, 0]


def test_laagste_kosten_betaald_alleen_als_gratis_te_weinig_geeft(orch: Orchestrator) -> None:
    gratis = Fake("direct:gratis", [rel(f"De.Film.2020.g{i}") for i in range(3)], free=True)
    betaald = Fake("direct:betaald", [rel("De.Film.2020.betaald")])
    out = orch.search("laagste_kosten", movie(), [betaald.indexer, gratis.indexer],
                      {"direct:betaald": score(0.99), "direct:gratis": score(0.4)})
    assert out.rounds == [planner.FIRST] and not out.fallback_used and betaald.calls == []
    assert out.not_selected == ["direct:betaald"]
    gratis.results = gratis.results[:1]
    out = orch.search("laagste_kosten", movie(year=2020), [betaald.indexer, gratis.indexer])
    assert out.rounds == [planner.FIRST, planner.FALLBACK] and out.fallback_used and len(betaald.calls) == 1
    assert by_id(out)["direct:betaald"].round == planner.FALLBACK


def test_minimaal_api_verbruik_een_tegelijk_en_laat_quotum_staan(orch: Orchestrator) -> None:
    leeg = Fake("direct:leeg", delay=0.02)
    raak = Fake("direct:raak", [rel("De.Film.2020")], delay=0.02)
    derde = Fake("direct:derde", [rel("De.Film.2020.derde")])
    krap = Fake("direct:krap", [rel("De.Film.2020.krap")], limits=RateSpec(daily_quota=10))
    for _ in range(8):
        orch.limiter.acquire("direct:krap", "krap.example", krap.indexer.limits)
        orch.limiter.release("krap.example")
    scores = {"direct:krap": score(0.99), "direct:leeg": score(0.9), "direct:raak": score(0.8),
              "direct:derde": score(0.7)}
    out = orch.search("minimaal_api_verbruik", movie(), [f.indexer for f in (derde, raak, leeg, krap)], scores)
    rep = by_id(out)
    assert rep["direct:krap"].status == "backoff" and "Quotumreserve" in rep["direct:krap"].message
    assert (len(leeg.calls), len(raak.calls), len(derde.calls), len(krap.calls)) == (1, 1, 0, 0)
    assert Fake.peak == 1 and out.budget["requests"]["used"] == 2 and out.sufficient
    assert "direct:derde" in out.not_selected
    # een profiel zonder reserve mag de laatste ruimte wel gebruiken
    out = orch.search("gebalanceerd", movie(), [krap.indexer], scores)
    assert by_id(out)["direct:krap"].status == "ok"


def test_herstelzoekopdracht_mag_het_andere_protocol_proberen(orch: Orchestrator) -> None:
    nzb = Fake("direct:nzb")
    tor = Fake("direct:tor", [rel("De.Film.2020.1080p", "torrent", infohash_v1="c" * 40)], protocol="torrent")
    req = SearchRequest(kind="movie", titles=("De Film",), protocols=frozenset({"usenet"}), origin="herstel",
                        media_ref="mg:1")
    out = orch.search("herstelzoekopdracht", req, [nzb.indexer, tor.indexer])
    assert by_id(out)["direct:tor"].status == "skipped_scope" and tor.calls == [] and not out.items
    out = orch.search("herstelzoekopdracht", SearchRequest(**{**req.__dict__, "allow_cross_protocol": True}),
                      [nzb.indexer, tor.indexer])
    assert out.rounds == [planner.FIRST, planner.OTHER_PROTOCOL] and len(out.items) == 1 and out.fallback_used
    # andere profielen wisselen nooit van protocol, ook niet als de vraag het toestaat
    other = SearchRequest(kind="movie", titles=("De Film",), protocols=frozenset({"usenet"}),
                          allow_cross_protocol=True)
    out = Orchestrator(limiter=IndexerLimiter()).search("maximale_dekking", other, [nzb.indexer, tor.indexer])
    assert by_id(out)["direct:tor"].status == "skipped_scope"


# ---- audit N5, N4: de planner leest ``search_hints`` van de Indexer Autopilot echt -----------------------------------
def _met_hints(monkeypatch: pytest.MonkeyPatch, states: dict[str, dict[str, object]]) -> list[object]:
    """Vier bronnen zoals de zoekdienst ze bouwt: de hints komen uit een echte Autopilot (geheugenopslag) via
    ``sources.autopilot_hints`` en ``sources.hint_fields``, niet uit een met de hand gezet veld."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from mso.features.indexer_autopilot import api as autopilot_api
    from mso.features.indexer_autopilot.engine import Autopilot
    from mso.features.indexer_autopilot.store import MemoryStore, new_state
    from mso.features.search_orchestrator import sources

    nu = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    store = MemoryStore()
    for slug, velden in states.items():
        st = {**new_state(slug), **velden}
        if st.get("spared_until") == "straks":
            st["spared_until"] = nu + timedelta(hours=1)
        elif st.get("spared_until") == "voorbij":
            st["spared_until"] = nu - timedelta(hours=1)
        store.save_state(st)
    monkeypatch.setattr(autopilot_api, "AUTOPILOT", Autopilot(store, None, clock=lambda: nu))
    hints = sources.autopilot_hints()
    return [replace(Fake(f"direct:{slug}").indexer, **sources.hint_fields(hints.get(slug)))
            for slug in ("a", "b", "c", "d")]


def test_autopilot_ontzien_en_prioriteit_veranderen_de_zoekvolgorde_echt(monkeypatch: pytest.MonkeyPatch) -> None:
    scores = {"direct:a": score(0.9), "direct:b": score(0.8), "direct:c": score(0.7), "direct:d": score(0.6)}
    profiel = profiles.get("gebalanceerd")

    def volgorde(states: dict[str, dict[str, object]]) -> list[str]:
        plan = planner.plan(profiel, movie(), _met_hints(monkeypatch, states), scores, DEFAULT_WEIGHTS)
        return [p.indexer.source_id for _, items in plan.rounds for p in items]

    zonder = volgorde({})
    assert zonder == ["direct:a", "direct:b", "direct:c", "direct:d"]                # alleen de score
    # ontzien: de beste bron gaat achteraan en valt uit de eerste keus zodra er genoeg andere zijn
    ontzien = volgorde({"a": {"spared_until": "straks"}})
    assert ontzien == ["direct:b", "direct:c", "direct:d", "direct:a"] and ontzien != zonder
    assert volgorde({"a": {"spared_until": "voorbij"}}) == zonder                    # verlopen: weer gewoon
    # prioriteit: de vastgelegde zoekvolgorde gaat vóór de score
    assert volgorde({"d": {"priority": 1}, "c": {"priority": 2}}) == ["direct:d", "direct:c", "direct:a", "direct:b"]
    # samen: ontzien weegt zwaarder dan prioriteit
    assert volgorde({"d": {"priority": 1, "spared_until": "straks"}, "c": {"priority": 2}}) == [
        "direct:c", "direct:a", "direct:b", "direct:d"]


def test_ontziene_bron_wordt_overgeslagen_als_er_genoeg_andere_zijn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Met meer bronnen dan de eerste keus groot is, wordt een ontziene bron in de eerste ronde niet bevraagd."""
    profiel = profiles.get("gebalanceerd")
    fakes = {f"direct:n{i}": Fake(f"direct:n{i}") for i in range(profiel.top_k + 1)}
    scores = {sid: score(0.9 - i / 100) for i, sid in enumerate(fakes)}
    beste = next(iter(fakes))
    from dataclasses import replace

    def eerste(spared: bool) -> list[str]:
        ixs = [replace(f.indexer, spared=spared and sid == beste) for sid, f in fakes.items()]
        return ids(planner.plan(profiel, movie(), ixs, scores, DEFAULT_WEIGHTS), planner.FIRST)

    assert beste in eerste(False) and beste not in eerste(True)


def test_zonder_autopilot_toestand_of_bij_een_fout_zijn_er_geen_hints(monkeypatch: pytest.MonkeyPatch) -> None:
    from mso.features.indexer_autopilot import api as autopilot_api
    from mso.features.search_orchestrator import sources

    class Stuk:
        def search_hints(self) -> dict[str, object]:
            raise RuntimeError("opslag onbereikbaar")

    monkeypatch.setattr(autopilot_api, "AUTOPILOT", Stuk())
    assert sources.autopilot_hints() == {}
    assert sources.hint_fields(None) == {"spared": False, "autopilot_priority": None}
