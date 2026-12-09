"""S6: kringregels (circulaire zoekvragen worden geweigerd) en het contract met de Recovery Engine."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from test_search_orchestrator_support import Fake, by_id, hanging, movie, new_orchestrator, rel, score, speed_up

from mso.features.search_orchestrator import chain, planner, profiles, recovery
from mso.features.search_orchestrator.models import SearchRequest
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


def test_circulaire_aanvraag_wordt_geweigerd(orch: Orchestrator) -> None:
    bron = Fake("direct:bron", [rel("De.Film.2020")])
    for visited, code in ((("prowlarr", "mso"), "cycle_detected"), (("mso",), "cycle_detected"),
                          (("a", "b", "c"), "hop_limit")):
        with pytest.raises(chain.Refused) as exc:
            orch.search("gebalanceerd", movie(origin="feed", visited=visited), [bron.indexer])
        assert exc.value.code == code
    assert bron.calls == [], "een geweigerde vraag bereikt geen enkele bron"
    assert orch.status()["budget"]["per_profile"]["gebalanceerd"] == {"refused": 3}
    # een andere knoopnaam voor deze installatie
    with pytest.raises(chain.Refused):
        orch.search("gebalanceerd", movie(visited=("nas-1",)), [bron.indexer], me="nas-1")
    assert len(orch.search("gebalanceerd", movie(origin="feed", visited=("sonarr",)), [bron.indexer]).items) == 1


def test_feedvraag_gaat_nooit_naar_prowlarr_en_nooit_terug_naar_de_vrager(orch: Orchestrator) -> None:
    fakes = {sid: Fake(sid, [rel(f"De.Film.2020.{i}")]) for i, sid in enumerate(
        ("direct:bron", "prowlarr:7", "mediaguard:1", "sonarr:main", "radarr:4k", "direct:langs"))}
    everyone = [f.indexer for f in fakes.values()]
    out = orch.search("maximale_dekking", movie(origin="feed", visited=("radarr", "direct:langs")), everyone)
    rep = by_id(out)
    assert {sid: s.status for sid, s in rep.items()} == {
        "direct:bron": "ok", "prowlarr:7": "skipped_cycle", "mediaguard:1": "skipped_cycle",
        "sonarr:main": "skipped_cycle", "radarr:4k": "skipped_cycle", "direct:langs": "skipped_cycle"}
    assert [sid for sid, f in fakes.items() if f.calls] == ["direct:bron"]
    assert "nooit naar Prowlarr" in rep["prowlarr:7"].message and "al in de keten" in rep["direct:langs"].message
    # vanuit de UI mag Prowlarr als bron, MediaGuard en de forks nooit
    out = orch.search("maximale_dekking", movie(), everyone)
    assert sorted(sid for sid, s in by_id(out).items() if s.status == "ok") == ["direct:bron", "direct:langs",
                                                                               "prowlarr:7"]


def test_feedvraag_start_nooit_een_herstelzoekopdracht(orch: Orchestrator) -> None:
    bron = Fake("direct:bron", [rel("De.Film.2020")])
    for origin in ("feed", "ui", "automatisering", "diagnose"):
        with pytest.raises(chain.Refused) as exc:
            orch.search(profiles.RECOVERY, movie(origin=origin), [bron.indexer])
        assert exc.value.code == "cycle_detected"
    assert bron.calls == []
    assert not chain.may_start_recovery(movie(origin="feed")), "herzoek → feedvraag → geen tweede herzoek"
    assert not chain.may_start_recovery(movie(origin="herstel"))
    assert chain.may_start_recovery(movie(origin="ui")) and chain.may_start_recovery(movie(origin="automatisering"))
    with pytest.raises(ValueError):
        movie(origin="onbekend")


def test_een_bron_die_in_dit_proces_terugvraagt_wordt_geweigerd(orch: Orchestrator) -> None:
    inner = Fake("direct:binnen", [rel("De.Film.2020")])
    seen: list[str] = []

    def callback(query: Any) -> list[Any]:
        try:
            return orch.search("gebalanceerd", movie(limit=7), [inner.indexer]).items
        except chain.Refused as exc:
            seen.append(exc.code)
            raise

    lus = Fake("direct:lus")
    lus.indexer.run = callback
    out = orch.search("gebalanceerd", movie(), [lus.indexer])
    assert seen == ["cycle_detected"] and inner.calls == [] and by_id(out)["direct:lus"].status == "error"
    # daarna werkt een gewone zoekvraag in dezelfde draden weer
    assert len(orch.search("gebalanceerd", movie(limit=8), [inner.indexer]).items) == 1


def test_hooguit_een_verzoek_per_bovenstroomse_bron(orch: Orchestrator) -> None:
    a = Fake("direct:a", [rel("De.Film.2020")], upstream="idx.example:443/api")
    b = Fake("direct:b", [rel("De.Film.2020.b")], upstream="idx.example:443/api")
    c = Fake("direct:c", [rel("De.Film.2020.c")], upstream="ander.example:443/api")
    out = orch.search("maximale_dekking", movie(), [a.indexer, b.indexer, c.indexer],
                      {"direct:a": score(0.5), "direct:b": score(0.9), "direct:c": score(0.7)})
    rep = by_id(out)
    assert (len(a.calls), len(b.calls), len(c.calls)) == (0, 1, 1), "de best scorende van de twee blijft over"
    assert rep["direct:a"].status == "skipped_cycle" and "direct:b" in rep["direct:a"].message


def test_bron_graaf_als_extra_controle(orch: Orchestrator) -> None:
    zelf = Fake("direct:zelf", [rel("De.Film.2020")])
    bron = Fake("direct:bron", [rel("De.Film.2020.b")])
    check = lambda sid: "Zou terugkomen bij de aanroeper: direct:zelf → mso" if sid == "direct:zelf" else ""  # noqa: E731
    out = orch.search("gebalanceerd", movie(), [zelf.indexer, bron.indexer], target_check=check)
    assert by_id(out)["direct:zelf"].status == "skipped_cycle" and zelf.calls == [] and len(bron.calls) == 1


def test_per_item_loopt_hooguit_een_herstelzoekopdracht(orch: Orchestrator, hang) -> None:  # type: ignore[no-untyped-def]
    traag = Fake("direct:traag", hang=hang)
    first = threading.Thread(target=recovery.find_candidates, args=(movie(), [traag.indexer]),
                             kwargs={"media_ref": "mg:42", "suitable": lambda r: True, "orchestrator": orch})
    first.start()
    while not traag.calls:
        time.sleep(0.005)
    assert orch.status()["recovery_running"] == 1
    ander = Fake("direct:ander", [rel("De.Film.2020")])
    with pytest.raises(chain.Refused) as exc:
        recovery.find_candidates(movie(), [ander.indexer], media_ref="mg:42", suitable=lambda r: True,
                                 orchestrator=orch)
    assert exc.value.code == "cycle_detected" and ander.calls == []
    # een ander item mag wel, en een gewone (feed)vraag naar dezelfde titel is een gewone vraag
    assert recovery.find_candidates(movie(), [ander.indexer], media_ref="mg:43", suitable=lambda r: True,
                                    orchestrator=orch).items
    assert orch.search("gebalanceerd", movie(origin="feed"), [ander.indexer]).items
    hang.set()
    first.join(5)
    assert orch.status()["recovery_running"] == 0
    with pytest.raises(ValueError):
        recovery.find_candidates(movie(), [ander.indexer], media_ref="", suitable=lambda r: True, orchestrator=orch)


def test_fallback_bij_onvoldoende_geschikte_resultaten(orch: Orchestrator) -> None:
    """De kwaliteitseis komt van de vrager (MediaGuard via de Recovery Engine); de orchestrator zoekt alleen verder."""
    def geschikt(r: Any) -> bool:
        return (r.parsed.resolution or 0) >= 1080

    eerste = [Fake(f"direct:e{i}", [rel(f"De.Film.2020.720p.e{i}", size_bytes=100 + i)]) for i in range(10)]
    terugval = [Fake(f"direct:t{i}", [rel(f"De.Film.2020.1080p.t{i}", size_bytes=200 + i)]) for i in range(2)]
    torrent = Fake("direct:tor", [rel("De.Film.2020.1080p.tor", "torrent", infohash_v1="e" * 40),
                                  rel("De.Film.2020.2160p.tor", "torrent", infohash_v1="f" * 40)], protocol="torrent")
    scores = {**{f.indexer.source_id: score(0.9) for f in eerste},
              **{f.indexer.source_id: score(0.4) for f in terugval}, "direct:tor": score(0.9)}
    everyone = [f.indexer for f in (*eerste, *terugval, torrent)]
    req = SearchRequest(kind="movie", titles=("De Film",), protocols=frozenset({"usenet"}))
    out = recovery.find_candidates(req, everyone, media_ref="mg:7", suitable=geschikt, scores=scores,
                                   orchestrator=orch)
    assert out.rounds == [planner.FIRST, planner.FALLBACK, planner.OTHER_PROTOCOL] and out.fallback_used
    assert out.suitable == 4 and out.sufficient and len(out.items) == 14
    assert out.budget["requests"]["used"] == 13 <= profiles.get(profiles.RECOVERY).max_requests
    assert out.decision_owner == "mediaguard", "de orchestrator levert kandidaten en beslist niets"
    assert len(out.items) == 14, "ook ongeschikte resultaten blijven zichtbaar: filteren doet de vrager"
    # het andere protocol alleen als de vrager het toestaat
    for f in (*eerste, *terugval, torrent):
        f.calls.clear()
    out = recovery.find_candidates(req, everyone, media_ref="mg:8", suitable=geschikt, scores=scores,
                                   allow_cross_protocol=False, orchestrator=orch)
    assert out.rounds == [planner.FIRST, planner.FALLBACK] and torrent.calls == []
    assert out.suitable == 2 and not out.sufficient, "te weinig: dat staat eerlijk in de uitslag"
    # genoeg geschikte resultaten in de eerste ronde: geen terugval, geen extra verzoeken
    for i, f in enumerate(eerste[:3]):
        f.results = [rel(f"De.Film.2020.1080p.e{i}", size_bytes=300 + i)]
    for f in (*eerste, *terugval, torrent):
        f.calls.clear()
    out = recovery.find_candidates(req, everyone, media_ref="mg:9", suitable=geschikt, scores=scores,
                                   orchestrator=orch)
    assert out.rounds == [planner.FIRST] and not out.fallback_used and out.sufficient
    assert not any(f.calls for f in (*terugval, torrent)) and set(out.not_selected) == {"direct:t0", "direct:t1",
                                                                                         "direct:tor"}


def test_fallback_blijft_binnen_het_zoekbudget(orch: Orchestrator, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace
    p = profiles.get(profiles.RECOVERY)
    monkeypatch.setitem(profiles.PROFILES, p.key, replace(p, top_k=3, fallback_k=6, max_requests=5))
    fakes = [Fake(f"direct:b{i}") for i in range(12)]
    out = recovery.find_candidates(movie(), [f.indexer for f in fakes], media_ref="mg:1", suitable=lambda r: False,
                                   orchestrator=orch)
    assert sum(len(f.calls) for f in fakes) == 5 == out.budget["requests"]["used"] and not out.sufficient
    assert len(out.not_selected) == 7


def test_gewone_profielen_vallen_terug_op_lager_gerangschikte_bronnen(orch: Orchestrator) -> None:
    top = [Fake(f"direct:top{i}") for i in range(8)]
    rest = [Fake(f"direct:rest{i}", [rel(f"De.Film.2020.r{i}", size_bytes=50 + i)]) for i in range(6)]
    scores = {**{f.indexer.source_id: score(0.9) for f in top}, **{f.indexer.source_id: score(0.3) for f in rest}}
    out = orch.search("gebalanceerd", movie(), [f.indexer for f in (*rest, *top)], scores)
    p = profiles.get("gebalanceerd")
    assert out.rounds == [planner.FIRST, planner.FALLBACK] and len(out.items) == p.fallback_k and out.sufficient
    assert sum(len(f.calls) for f in rest) == p.fallback_k and all(len(f.calls) == 1 for f in top)
    assert {s.round for s in out.sources if s.source_id.startswith("direct:rest")} == {planner.FALLBACK}
