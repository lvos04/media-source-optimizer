"""Aansluiting van de zoekdienst, de eigen Newznab/Torznab-feeds en het herstelresultaat op de Native Indexer
Engine en de zoekorchestrator (golf 2, spoor G2-1). Zonder database: een lege nepdatabase geeft overal de
standaardinstelling, de indexers zijn de simulators uit ``msomocks``. Prowlarr is nergens ingericht."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from msomocks import newznab as nz
from test_indexer_adapters_protocols import BASE, KEY, resolver, via

from mso import db as dbmod
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine import fetch, health
from mso.features.indexer_engine.adapters import common
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexers import registry
from mso.features.newznab_server import keys
from mso.features.newznab_server.api import newznab_router
from mso.features.recovery import result as recovery_result
from mso.features.search import native, service
from mso.features.search.models import SearchQuery
from mso.features.search_orchestrator import sources as orchestrator_sources
from mso.features.search_orchestrator.cache import QueryCache
from mso.features.search_orchestrator.service import ORCHESTRATOR

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie" / "xml"
FEED_KEY = "afnemer-proefsleutel"


class LegeDb:
    """Geen rijen, geen fouten: elke instelling valt terug op haar standaardwaarde."""

    def fetchone(self, *a: Any, **k: Any) -> None:
        return None

    def fetchall(self, *a: Any, **k: Any) -> list[Any]:
        return []

    def execute(self, *a: Any, **k: Any) -> None:
        return None


def rij(slug: str, kind: str, **extra: Any) -> dict[str, Any]:
    return {"id": 1, "slug": slug, "label": slug.title(), "kind": kind, "url": BASE, "api_path": "/api",
            "enabled": True, "private": False, "scopes": ["normal", "anime"], "caps": {}, "timeout_s": 5,
            "rate_per_min": 1000, "daily_quota": 0, "adapter": kind, "lifecycle": "actief", **extra}


@pytest.fixture()
def keten(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """De zoekdienst met twee eigen indexers op de engine (Newznab en Torznab) en verder niets."""
    apps = {"usenet": nz.create_app(apikey=KEY, protocol="usenet"),
            "torrent": nz.create_app(apikey=KEY, protocol="torrent")}
    rows = [rij("nzb", "newznab"), rij("tor", "torznab")]
    seen: list[str] = []
    transports = {slug: via(apps[proto]) for slug, proto in (("nzb", "usenet"), ("tor", "torrent"))}

    def transport_for(slug: str) -> httpx.MockTransport:
        inner = transports[slug]

        def handle(request: httpx.Request) -> httpx.Response:
            seen.append(f"{slug} {request.headers['host']}{request.url.path}")
            return inner.handle_request(request)

        return httpx.MockTransport(handle)

    echte_bind, breakers = health.bind, Breakers()

    def bind(row: dict[str, Any]) -> tuple[Any, Any]:
        adapter, ctx = echte_bind(row)
        ctx.fetch_options.update(transport=transport_for(row["slug"]), resolver=resolver)
        ctx.breakers = breakers
        ctx.secret_source = {f"indexer.{row['slug']}.api_key": KEY}.get
        return adapter, ctx

    def verboden(*a: Any, **k: Any) -> Any:
        raise AssertionError("Prowlarr mag niet bevraagd worden")

    tokens = itertools.count(1)

    def cache(items: list[Any], _sources: Any) -> None:
        for r in items:
            r.extra["token"] = f"tok{next(tokens)}"

    monkeypatch.setattr(dbmod, "_db", LegeDb())
    monkeypatch.setattr(health, "bind", bind)
    monkeypatch.setattr(registry, "list_rows", lambda **_: [dict(r) for r in rows])
    monkeypatch.setattr(registry, "count_usage", lambda *a, **k: None)
    monkeypatch.setattr(service, "_search_prowlarr", verboden)
    monkeypatch.setattr(service, "_prowlarr_with_retry", verboden)
    monkeypatch.setattr(service, "_cache", cache)
    monkeypatch.setattr(service, "_source_rows", lambda: {
        f"direct:{r['slug']}": {"id": f"direct:{r['slug']}", "private": False, "scopes": r["scopes"]} for r in rows})
    monkeypatch.setattr(keys, "lookup", lambda key: (
        {"id": 1, "label": "mediaguard", "node": "mediaguard", "rate_per_min": 0, "daily_quota": None}
        if key == FEED_KEY else None))
    monkeypatch.setattr(ORCHESTRATOR, "cache", QueryCache())
    monkeypatch.setattr(ORCHESTRATOR, "breakers", breakers)
    orchestrator_sources.reset()
    app = FastAPI()
    app.include_router(newznab_router)
    return {"client": TestClient(app), "seen": seen, "rows": rows}


# ---- XInclude: geweigerd in de ophaallaag zelf --------------------------------------------------------------------


def test_parse_xml_weigert_xinclude() -> None:
    for body in ((VECTOREN / "xinclude.xml").read_bytes(),
                 b'<rss xmlns:xi="http://www.w3.org/2001/XInclude"><xi:include href="file:///etc/hostname"/></rss>'):
        with pytest.raises(EngineError) as fout:
            fetch.parse_xml(body)
        assert fout.value.status == "parse_error"
    assert fetch.parse_xml(b"<rss><channel/></rss>").tag == "rss"
    assert common.XINCLUDE == fetch.XINCLUDE  # de adapters leunen op dezelfde weigering
    with pytest.raises(EngineError):
        common.safe_xml(b'<a xmlns:xi="http://www.w3.org/2001/XInclude"><xi:fallback/></a>')


# ---- binding van een rij aan een adapter --------------------------------------------------------------------------


def test_bind_kiest_de_adapter_uit_de_rij() -> None:
    assert {"newznab", "torznab", "spotweb", "definition"} <= set(C.ADAPTERS)  # S2 en S3 aangemeld bij S1
    adapter, ctx = health.bind(rij("nzb", "newznab", adapter=None))  # bestaande rij: adapter volgt uit ``kind``
    assert adapter is not None and adapter.name == "newznab"
    assert ctx.source_id == "direct:nzb" and ctx.access_class == "K1"  # zonder klasse: strengste publieke (B2)
    assert health.bind(rij("lan", "newznab", access_class="K7"))[1].access_class == "K7"  # K7 alleen uitdrukkelijk
    adapter, ctx = health.bind(rij("tor", "newznab", adapter="torznab", access_class="K2"))
    assert adapter is not None and adapter.name == "torznab" and ctx.access_class == "K2"
    assert health.bind(rij("x", "newznab", adapter="bestaat-niet"))[0] is None


def test_alleen_actief_en_proef_worden_bevraagd() -> None:
    assert native.searched(rij("a", "newznab")) and native.searched(rij("a", "newznab", lifecycle="proef"))
    assert not native.searched(rij("a", "newznab", lifecycle="quarantaine"))
    assert native.status_for("breaker_open") == "backoff" and native.status_for("iets-onbekends") == "error"


# ---- MSO zoekt volledig zonder Prowlarr ---------------------------------------------------------------------------


def test_zoekdienst_zonder_prowlarr_via_engine_en_orchestrator(keten: dict[str, Any]) -> None:
    res = service.search(SearchQuery(q="The Expanse", kind="tvsearch", season=2, episode=5), actor="test")
    assert res.items and all("Expanse" in r.title for r in res.items)
    assert {r.source_id for r in res.items} <= {"direct:nzb", "direct:tor"}
    assert res.engine and res.engine["decision_owner"] == "mediaguard" and res.engine["profile"]
    gemeld = {s.source_id: s.status for s in res.sources}
    assert gemeld.get("direct:nzb") == "ok" and "prowlarr" not in gemeld and "engine" not in gemeld
    assert keten["seen"] and all(s.split(" ", 1)[1].startswith("indexer.example/") for s in keten["seen"])
    assert all("engine" not in r.trace for r in res.items)


@pytest.mark.parametrize(("pad", "slug", "bron"), [("/newznab/api", "nzb", "direct:nzb"),
                                                    ("/torznab/api", "tor", "direct:tor")])
def test_feed_zoekt_via_de_eigen_indexers(keten: dict[str, Any], pad: str, slug: str, bron: str) -> None:
    r = keten["client"].get(pad, params={"t": "tvsearch", "q": "The Expanse", "season": "2", "ep": "5",
                                          "apikey": FEED_KEY})
    assert r.status_code == 200, r.text
    assert "<item>" in r.text and "Expanse" in r.text
    assert f"{pad}?t=get" in r.text  # de download loopt via MSO, niet rechtstreeks naar de indexer
    assert KEY not in r.text  # de sleutel van de indexer lekt niet naar de afnemer
    assert keten["seen"] and {s.split(" ", 1)[0] for s in keten["seen"]} == {slug}  # alleen het gevraagde protocol


def test_feed_zonder_zoektekst_geeft_de_nieuwste_releases(keten: dict[str, Any]) -> None:
    r = keten["client"].get("/newznab/api", params={"t": "search", "apikey": FEED_KEY})
    assert r.status_code == 200 and "<item>" in r.text
    assert {s.split(" ", 1)[0] for s in keten["seen"]} == {"nzb"}


def test_feed_weigert_een_onbekende_sleutel(keten: dict[str, Any]) -> None:
    r = keten["client"].get("/newznab/api", params={"t": "search", "q": "x", "apikey": "fout"})
    assert 'code="100"' in r.text and not keten["seen"]


def test_falende_indexer_breekt_de_zoekvraag_niet(keten: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    stuk = nz.create_app(apikey="andere-sleutel", protocol="usenet")  # de indexer weigert onze sleutel
    echte = health.bind

    def bind(row: dict[str, Any]) -> tuple[Any, Any]:
        adapter, ctx = echte(row)
        if row["slug"] == "nzb":
            ctx.fetch_options["transport"] = via(stuk)
        return adapter, ctx

    monkeypatch.setattr(health, "bind", bind)
    res = service.search(SearchQuery(q="The Expanse", kind="tvsearch", season=2, episode=5), actor="test")
    gemeld = {s.source_id: s.status for s in res.sources}
    assert gemeld["direct:nzb"] == "auth_error"
    assert all(r.source_id == "direct:tor" for r in res.items)


# ---- RecoveryResult -----------------------------------------------------------------------------------------------


def uitkomst(**over: Any) -> dict[str, Any]:
    engine = {"profile": "herstelzoekopdracht", "rounds": ["eerste"], "fallback_used": False,
              "budget": {"requests": {"used": 2, "limit": 12}, "time_s": {"used": 1.5, "limit": 60}}}
    kandidaat = {"release_key": "k1", "protocol": "usenet", "source_id": "direct:nzb", "size_bytes": 10,
                 "seeders": None, "age_days": 3, "score": 0.8, "title": "Serie.S01E01.1080p apikey=GEHEIM123456",
                 "download_url": "https://indexer.example/get?apikey=GEHEIM123456", "magnet": "magnet:?xt=urn:x",
                 "token": "tok1", "also_from": ["direct:tor"]}
    base = {"media_ref": "mg:42", "requirements": {"policy_verified": True}, "accepted": [kandidaat],
            "counts": {"total": 4, "accepted": 1, "rejected": 3},
            "search": {"engine": engine, "sources": [
                {"source_id": "direct:nzb", "status": "ok", "count": 4, "message": "apikey=GEHEIM123456"},
                {"source_id": "direct:tor", "status": "backoff", "count": 0}]}}
    return {**base, **over}


def test_recoveryresult_found_zonder_geheimen() -> None:
    r = recovery_result.build(uitkomst(), audit_id=7).as_dict()
    assert r["status"] == "found" and r["decision_owner"] == "mediaguard" and r["audit_id"] == 7
    assert r["contract"] == recovery_result.CONTRACT and r["media_ref"] == "mg:42"
    assert r["budget"]["profile"] == "herstelzoekopdracht"
    assert r["budget"]["requests"] == {"used": 1, "limit": 12}  # alleen de bron die echt bevraagd is
    assert r["sources"] == [{"source_id": "direct:nzb", "status": "ok", "count": 4},
                            {"source_id": "direct:tor", "status": "backoff", "count": 0}]
    (kandidaat,) = r["candidates"]
    assert kandidaat["release_key"] == "k1" and kandidaat["also_from"] == ["direct:tor"]
    assert not {"download_url", "magnet", "token"} & set(kandidaat)
    assert "GEHEIM123456" not in repr(r) and "magnet:" not in repr(r)


def test_recoveryresult_statussen() -> None:
    res = uitkomst()
    res["search"]["engine"]["fallback_used"] = True
    assert recovery_result.build(res).status == "fallback_used"
    leeg = recovery_result.build(uitkomst(accepted=[]))
    assert leeg.status == "exhausted" and leeg.candidates == [] and "3 afgewezen" in leeg.reason
    # geweigerde vraag (kring), geen enkele bevraagde bron, of onleesbare eisen van MediaGuard: geen kandidaten
    geweigerd = uitkomst()
    geweigerd["search"]["engine"] = {"refused": "cycle_detected: kring"}
    onbevraagd = uitkomst()
    onbevraagd["search"]["sources"] = [{"source_id": "direct:nzb", "status": "backoff", "count": 0}]
    for res in (geweigerd, onbevraagd, uitkomst(requirements={"policy_verified": False}), uitkomst(search={})):
        r = recovery_result.build(res)
        assert r.status == "blocked" and r.reason and r.candidates == [] and r.decision_owner == "mediaguard"
    # buiten MediaGuard om (eigen verwijzing) is er geen beleid van MediaGuard om te lezen
    assert recovery_result.build(uitkomst(media_ref="tmdb:1", requirements={})).status == "found"


def test_recoveryresult_is_niet_te_vervalsen() -> None:
    with pytest.raises(ValueError):
        recovery_result.RecoveryResult("mg:1", "gelukt")
    with pytest.raises(ValueError):
        recovery_result.RecoveryResult("mg:1", "found", decision_owner="mso")
    assert len(recovery_result.build(uitkomst(accepted=[{"release_key": str(i)} for i in range(25)])).candidates) \
        == recovery_result.MAX_CANDIDATES


def test_recoveryresult_wordt_vastgelegd(monkeypatch: pytest.MonkeyPatch) -> None:
    gelogd: list[tuple[Any, ...]] = []

    def audit(actor: str, action: str, summary: str, **kw: Any) -> int:
        gelogd.append((actor, action, kw["target"], kw["detail"]))
        return 99

    monkeypatch.setattr(recovery_result, "audit", audit)
    r = recovery_result.record(uitkomst(), "recovery")
    assert r.audit_id == 99 and r.status == "found"
    (actor, action, target, detail), = gelogd
    assert (actor, action, target) == ("recovery", "recovery.result", "mg:42")
    assert detail["decision_owner"] == "mediaguard" and "candidates" not in detail
