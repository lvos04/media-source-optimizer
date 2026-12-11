"""Ketenproeven voor de Prowlarr-vervanging (golf 3A-plus): verse installatie, strategie C, migratie met terugval,
herstart en herstel.

LET OP: ALLES HIER IS MOCK. De indexers zijn de simulators uit ``msomocks`` (ASGI, in dit proces), Prowlarr is de
``MockProwlarr`` uit ``test_prowlarr_migration_flow``, en Sonarr, Radarr en MediaGuard zijn een testclient met hun
User-Agent en afnemerssleutel. De adressen zijn gereserveerde documentatienamen; er gaat niets het netwerk op. De
database is een echte PostgreSQL van de testomgeving. Niets hiervan bewijst gedrag op een echte TrueNAS, tegen een
echte Prowlarr, MediaGuard, Sonarr of Radarr, of tegen een echte indexer.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from defusedxml import ElementTree as DET
from msomocks import newznab as nz
from slice_a_helpers import search
from test_backup_indexer_tables import INDEXER, ROWS, insert, snapshot
from test_indexer_adapters_protocols import resolver, via
from test_indexer_definitions_updater import Lab, inhoud
from test_prowlarr_migration_flow import BASE as MIGRATIE
from test_prowlarr_migration_flow import (  # noqa: F401  (``prowlarr`` is de MOCK-fixture)
    OWNER_KEY,
    PROWLARR_KEY,
    PROWLARR_URL,
    MockProwlarr,
    prowlarr,
    stap,
)

from mso import backups
from mso import settings_registry as sr
from mso.app import init_runtime
from mso.features.discovery import bundled, catalog, workflow
from mso.features.indexer_definitions import updater as U
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine import health
from mso.features.indexer_engine.breaker import BREAKERS
from mso.features.indexers import registry
from mso.features.prowlarr_migration import shadow, steps
from mso.features.recovery import candidates
from mso.features.recovery import result as recovery_result
from mso.features.search import service
from mso.features.search.models import SearchQuery
from mso.features.search_orchestrator import sources as orchestrator_sources
from mso.features.search_orchestrator.service import ORCHESTRATOR
from mso.vault import get_vault

HERKOMST = {"source": "eigen/ketenproef (MOCK)", "version": "1", "retrieved": "2026-12-09",
            "license": "GPL-3.0-only", "sha256": "c" * 64, "modified": False}
NZB, TOR = "open-nzb", "open-tor"


@pytest.fixture(autouse=True)
def alleen_voorbeelden(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deze proeven gaan over de voorbeeldcatalogus en tellen haar regels; de echte open torrentbronnen uit
    ``bundled.OPEN_TORRENTS`` hebben hun eigen proef (``test_torrent_without_prowlarr.py``)."""
    monkeypatch.setattr(catalog, "BUNDLED", {**catalog.BUNDLED, "entries": bundled.EXAMPLES})


class Sims:
    """MOCK-indexers per hostnaam. ``seen`` = elk verzoek van de engine; ``prowlarr`` = elke poging om Prowlarr
    als zoekbron te bevragen (moet leeg blijven)."""

    def __init__(self) -> None:
        self.apps: dict[str, Any] = {}
        self.seen: list[str] = []
        self.prowlarr: list[str] = []

    def add(self, host: str, protocol: str = "usenet", apikey: str | None = None) -> Any:
        self.apps[host] = nz.create_app(apikey=apikey, protocol=protocol)  # type: ignore[arg-type]
        return self.apps[host]

    def transport(self, host: str) -> httpx.MockTransport:
        inner = via(self.apps[host]) if host in self.apps else None

        def handle(request: httpx.Request) -> httpx.Response:
            self.seen.append(f"{host}{request.url.path}")
            if inner is None:
                raise httpx.ConnectError(f"MOCK: {host} bestaat niet")
            return inner.handle_request(request)

        return httpx.MockTransport(handle)


@pytest.fixture()
def sims(monkeypatch: pytest.MonkeyPatch, app: Any) -> Sims:
    """Bindt elke indexer van de engine aan zijn MOCK en legt vast dat Prowlarr nooit als bron wordt bevraagd."""
    out = Sims()
    echte_bind = health.bind

    def bind(row: dict[str, Any]) -> tuple[Any, Any]:
        adapter, ctx = echte_bind(row)
        ctx.fetch_options.update(transport=out.transport(urlsplit(row["url"]).hostname or ""), resolver=resolver)
        return adapter, ctx

    def verboden(*a: Any, **k: Any) -> Any:
        out.prowlarr.append("zoekvraag")
        raise AssertionError("MOCK: Prowlarr mag niet bevraagd worden")

    monkeypatch.setattr(health, "bind", bind)
    monkeypatch.setattr(service, "_search_prowlarr", verboden)
    monkeypatch.setattr(service, "_prowlarr_with_retry", verboden)
    return out


def proef_via_engine(row: dict[str, Any]) -> dict[str, Any]:
    """Gezondheidsproef via de eigen engine (tegen de MOCK), in de vorm die de workflows verwachten."""
    _, uitslag = health.check_row(row)
    ok = uitslag.status == "ok"
    return {"ok": ok, "status": "healthy" if ok else uitslag.status, "message": uitslag.message,
            "error_status": None if ok else uitslag.status, "latency_ms": uitslag.latency_ms}


def zoek_via_engine(row: dict[str, Any], q: str, category: str) -> shadow.Found:
    adapter, ctx = health.bind(row)
    page = adapter.search(ctx, C.SearchQuery(q=q, categories=(shadow.CATEGORIES[category],), limit=shadow.LIMIT))
    return [{"title": r.title, "infohash": None} for r in adapter.parse(page)]


def regel(cid: str, adapter: str, protocol: str) -> dict[str, Any]:
    return {"id": cid, "label": cid, "adapter": adapter, "protocol": protocol, "url": f"https://{cid}.example.org",
            "categories": ["tv", "movies"], "scopes": ["normal"], "access": {"kind": "open"}, "provenance": HERKOMST}


def ontdek(db: Any, sims: Sims) -> list[dict[str, Any]]:
    """Verse installatie: drie ontdekkingsrondes brengen twee open MOCK-indexers van catalogus naar actief."""
    db.execute("UPDATE connectors SET enabled=true, url='http://localhost' WHERE id IN ('sabnzbd','qbittorrent')")
    sims.add(f"{NZB}.example.org")
    sims.add(f"{TOR}.example.org", protocol="torrent")
    hooks = workflow.Hooks(probe=lambda e: proef_via_engine(registry.get_row(e["direct_slug"])))
    rondes = [workflow.run("ketenproef", hooks)]  # alleen de meegeleverde voorbeelden
    catalog.store(catalog.CatalogFile.model_validate({"catalog": "ketenproef", "version": "1", "entries": [
        regel(NZB, "newznab", "usenet"), regel(TOR, "torznab", "torrent")]}), trust="kanaal", actor="test")
    sr.put({"discovery.trial_min_ok": 1}, "test")
    rondes.append(workflow.run("ketenproef", hooks))
    # de proefperiode is voorbij (de klok van de proef, niet van een echte installatie)
    db.execute("UPDATE discovery_state SET trial_until = now() - interval '1 day' WHERE lifecycle = 'proef'")
    rondes.append(workflow.run("ketenproef", hooks))
    return rondes


def feed_sleutel(admin: Any) -> str:
    info = admin.get("/api/v1/newznab/endpoint").json()
    return str(admin.post(f"/api/v1/newznab/consumers/{info['default_consumer']['id']}/reveal").json()["apikey"])


def bronnen(res: dict[str, Any]) -> dict[str, str]:
    """Uitslag per indexer (zonder de eigen header-index, die geen indexer is)."""
    return {s["source_id"]: s["status"] for s in res["sources"] if s["source_id"].startswith("direct:")}


def titels(r: Any) -> list[str]:
    assert r.status_code == 200, r.text
    return [i.findtext("title") for i in DET.fromstring(r.content).findall("./channel/item")]


# ------------------------------------------------------------------ (a) verse installatie zonder Prowlarr
def test_a_verse_installatie_zoekt_zonder_prowlarr(admin: Any, client: Any, db: Any, manage_mode: None,
                                                   sims: Sims) -> None:
    """MOCK. Standaardinstelling: eigen engine aan, geen Prowlarr gekoppeld; ontdekking, score, orchestrator en
    beide feeds leveren resultaten met nul verzoeken aan Prowlarr."""
    assert sr.get("search.native_engine") is True, "verse installatie: de eigen engine staat standaard aan"
    assert db.scalar("SELECT enabled FROM connectors WHERE id='prowlarr'") is False
    assert sr.get("indexers.onboarding_preference") == "gratis_zelf"

    eerste, tweede, derde = ontdek(db, sims)
    voorbeelden = len(catalog.BUNDLED["entries"])
    assert eerste["entries"] == eerste["steps"]["5_voorbeeld"] == voorbeelden > 0, "de catalogus is niet leeg"
    assert (tweede["steps"]["9_proef"], tweede["steps"]["10_gecontroleerd"]) == (2, 2)
    assert derde["steps"]["13_actief"] == 2
    assert {r["slug"]: r["enabled"] for r in registry.list_rows()} == {NZB: True, TOR: True}
    assert not any(".example/" in s for s in sims.seen), "een voorbeeldadres wordt nooit bevraagd"

    res = search(admin, q="Expanse", category="tv")
    assert res["items"] and bronnen(res) == {f"direct:{NZB}": "ok", f"direct:{TOR}": "ok"}
    direct = service.search(SearchQuery(q="Expanse", media_category="tv"), actor="test")
    assert direct.engine and direct.engine["profile"] and direct.engine["decision_owner"] == "mediaguard"
    orchestrator_sources.reset()
    scores = orchestrator_sources.load_scores("tv")[0]
    assert {f"direct:{NZB}", f"direct:{TOR}"} <= set(scores), "de score kent de ontdekte bronnen"

    key = feed_sleutel(admin)
    vraag = {"t": "tvsearch", "q": "The Expanse", "season": 2, "ep": 5, "apikey": key}
    assert titels(client.get("/newznab/api", params=vraag)), "de Newznab-feed levert resultaten"
    assert titels(client.get("/torznab/api", params=vraag)), "de Torznab-feed levert resultaten"

    assert sims.prowlarr == [], "nul verzoeken aan Prowlarr"
    assert sims.seen and {s.split("/", 1)[0] for s in sims.seen} == set(sims.apps)


# ------------------------------------------------------------------ (b) strategie C: MediaGuard direct
def test_b_strategie_c_feeds_en_herstelzoekopdracht(admin: Any, operator: Any, client: Any, db: Any,
                                                    manage_mode: None, sims: Sims) -> None:
    """MOCK. Sonarr, Radarr en MediaGuard zijn hier een testclient met User-Agent en afnemerssleutel: ze bevragen
    de feeds van MSO rechtstreeks; MSO levert kandidaten en MediaGuard blijft de beslisser."""
    ontdek(db, sims)
    key = feed_sleutel(admin)
    serie = client.get("/newznab/api", headers={"User-Agent": "Sonarr/4.0.9 (MOCK)"}, params={
        "t": "tvsearch", "q": "The Expanse", "season": 2, "ep": 5, "apikey": key})
    assert all("Expanse" in t for t in titels(serie)) and titels(serie)
    film = client.get("/torznab/api", headers={"User-Agent": "Radarr/5.9.1 (MOCK)"}, params={
        "t": "movie", "q": "Dune", "apikey": key})
    assert film.status_code == 200 and DET.fromstring(film.content).tag == "rss"

    r = operator.post("/api/v1/recovery/wanted", json={"title": "The Expanse", "media_category": "tv",
                                                        "season_number": 2, "episode_number": 5})
    assert r.status_code == 200, r.text
    gevonden = candidates.find_candidates(r.json()["media_ref"], actor="recovery")
    uitslag = recovery_result.record(gevonden, "recovery").as_dict()
    assert uitslag["decision_owner"] == "mediaguard" and uitslag["status"] == "found" and uitslag["candidates"]
    assert uitslag["audit_id"] and {s["source_id"] for s in uitslag["sources"]} >= {f"direct:{NZB}", f"direct:{TOR}"}
    tekst = json.dumps(uitslag)
    assert key not in tekst and "magnet:" not in tekst and "download_url" not in tekst
    with pytest.raises(ValueError):
        recovery_result.RecoveryResult("mg:1", "found", decision_owner="mso")  # MSO beslist nooit zelf

    # kringregel: een vraag die al langs MSO kwam, wordt geweigerd vóór er één bron wordt bevraagd
    voor = len(sims.seen)
    kring = client.get("/torznab/api", headers={"X-MSO-Trace": "t9;hop=1;visited=mso"},
                       params={"t": "search", "q": "Expanse", "apikey": key})
    assert kring.status_code == 508 and kring.headers["X-MSO-Refusal"] == "cycle_detected"
    assert len(sims.seen) == voor and sims.prowlarr == []


# ------------------------------------------------------------------ (c) migratie in dertien stappen en terugval
def test_c_migratie_van_prowlarr_en_volledige_terugval(admin: Any, db: Any, manage_mode: None,
                                                       prowlarr: MockProwlarr, sims: Sims,  # noqa: F811
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """MOCK-Prowlarr → inventaris → voorbeeld → eigen sleutel → test → schaduwvergelijking → goedkeuring →
    zelfstandig → volledige terugval. De back-up van stap 2 is echt (PostgreSQL van de testomgeving)."""
    monkeypatch.setattr(steps, "HOOKS", steps.Hooks(probe=proef_via_engine, native_search=zoek_via_engine))
    sims.add("nzbgeek.example", apikey=OWNER_KEY)
    sims.add("torz.example", protocol="torrent")
    db.execute("UPDATE connectors SET url=%s, enabled=true WHERE id='prowlarr'", (PROWLARR_URL,))
    get_vault().set("connector.prowlarr.api_key", PROWLARR_KEY)
    voor = db.fetchall("SELECT slug, enabled, url FROM direct_indexers ORDER BY slug")

    run = int(admin.post(f"{MIGRATIE}/start", json={}).json()["id"])
    assert stap(admin, run, 1)["result"]["controles"][0]["ok"]
    inventaris = stap(admin, run, 2)["result"]
    assert inventaris["indexers"] == 5 and db.scalar("SELECT count(*) FROM backups WHERE id=%s",
                                                     (inventaris["backup_id"],)) == 1
    stap(admin, run, 3)
    voorbeeld = admin.get(f"{MIGRATIE}/{run}/preview").json()
    assert [p["name"] for p in voorbeeld["overdraagbaar"]] == ["NZBgeek", "Open Torz"]
    assert {p["mapping"] for p in voorbeeld["niet_overdraagbaar"]} == {"geweigerd", "blijft_achter",
                                                                       "eigen_registratie"}
    assert stap(admin, run, 4)["result"]["overgenomen_geheimen"] == 0
    assert stap(admin, run, 5)["result"]["aangemaakt_in_proef"] == ["nzbgeek", "open-torz"]
    assert admin.post(f"{MIGRATIE}/{run}/indexers/1/secret", json={"value": OWNER_KEY}).status_code == 200
    zes = stap(admin, run, 6)["result"]
    assert (zes["getest"], zes["werkt"]) == (2, 2), "beide indexers getest via de eigen engine tegen de MOCK"
    rapport = admin.get(f"{MIGRATIE}/{run}").json()["shadow"]["rapport"]
    assert rapport["per_categorie"] and rapport["per_indexer"]
    assert "goedkeuring" in stap(admin, run, 7, 409)["detail"], "zonder goedkeuring gaat er niets door"
    stap(admin, run, 7, approve=True, accept_gaps=True)
    assert stap(admin, run, 8)["result"]["geactiveerd"] == ["nzbgeek", "open-torz"]
    stap(admin, run, 9)
    prowlarr.sync_level = "disabled"  # de eigenaar zet de synchronisatie in (MOCK-)Prowlarr zelf uit
    stap(admin, run, 10)
    stap(admin, run, 11)
    assert sr.get("search.prowlarr_enabled") is False

    # zelfstandig: de zoekvraag loopt over de eigen indexers en Prowlarr krijgt geen zoekverzoek meer
    zoekverzoeken = sum(1 for _, pad in prowlarr.calls if pad == "search")
    res = search(admin, q="Expanse", category="tv")
    assert res["items"] and bronnen(res) == {"direct:nzbgeek": "ok", "direct:open-torz": "ok"}
    assert sum(1 for _, pad in prowlarr.calls if pad == "search") == zoekverzoeken and sims.prowlarr == []
    stap(admin, run, 12, finish_observation=True)
    assert stap(admin, run, 13)["run"]["status"] == "afgerond"
    assert db.scalar("SELECT enabled FROM connectors WHERE id='prowlarr'") is False

    terug = admin.post(f"{MIGRATIE}/{run}/rollback", json={"reason": "ketenproef: toch terug"})
    assert terug.status_code == 200, terug.text
    assert terug.json()["run"]["status"] == "teruggedraaid" and terug.json()["result"]["prowlarr_gewijzigd"] is False
    assert db.fetchall("SELECT slug, enabled, url FROM direct_indexers ORDER BY slug") == voor
    assert sr.get("search.prowlarr_enabled") is True
    assert db.scalar("SELECT enabled FROM connectors WHERE id='prowlarr'") is True
    assert not get_vault().has("indexer.nzbgeek.api_key") and db.scalar("SELECT count(*) FROM newznab_consumers") == 0
    assert {m for m, _ in prowlarr.calls} == {"GET"}, "de MOCK-Prowlarr is alleen gelezen"
    assert all(geheim not in json.dumps(terug.json()) for geheim in (PROWLARR_KEY, OWNER_KEY))


# ------------------------------------------------------------------ (d) herstart, definitie-terugval en herstel
def test_d_herstart_definitieterugval_en_databaseherstel(admin: Any, db: Any, manage_mode: None,
                                                         sims: Sims) -> None:
    """MOCK-indexers, echte PostgreSQL. Een herstart is hier: de runtime opnieuw opbouwen en alle toestand in het
    geheugen weggooien (geen herstart van een container)."""
    ontdek(db, sims)
    assert search(admin, q="Expanse", category="tv")["items"]
    stand = db.fetchall("SELECT catalog_id, lifecycle, direct_slug FROM discovery_state ORDER BY catalog_id")
    indexers = db.fetchall("SELECT slug, enabled, lifecycle FROM direct_indexers ORDER BY slug")

    # crash midden in een ronde (regel zonder eindtijd), daarna herstart
    db.execute("INSERT INTO discovery_runs(trigger) VALUES ('afgebroken')")
    ORCHESTRATOR.cache.clear()
    BREAKERS.clear()
    orchestrator_sources.reset()
    init_runtime(db)
    assert db.fetchall("SELECT catalog_id, lifecycle, direct_slug FROM discovery_state ORDER BY catalog_id") == stand
    assert db.fetchall("SELECT slug, enabled, lifecycle FROM direct_indexers ORDER BY slug") == indexers
    assert sr.get("search.native_engine") is True
    na = workflow.run("na-herstart", workflow.Hooks(probe=lambda e: proef_via_engine(
        registry.get_row(e["direct_slug"]))))
    assert na["steps"].get("fouten", 0) == 0 and na["steps"]["10_gecontroleerd"] == 2
    assert search(admin, q="Expanse", category="tv")["items"], "na de herstart zoekt MSO verder zonder Prowlarr"

    # definities: een slechte bijwerking gaat in quarantaine en valt terug; de andere definitie blijft ongemoeid
    lab = Lab()
    lab.store = lab.m.store = U.StateStore()  # opslag in de database, zodat de stand een herstart overleeft
    lab.ronde({"mso-testlab-html": (1, inhoud()), "mso-testlab-twee": (1, inhoud("mso-testlab-twee"))})
    lab.actief()
    lab.m.observe("mso-testlab-html", 1, ok=95, failed=5, found=80)
    lab.ronde({"mso-testlab-html": (2, inhoud(**{"selector: td.size": "selector: td.maat"})),
               "mso-testlab-twee": (1, inhoud("mso-testlab-twee"))})
    lab.actief()
    assert lab.stand() == {2: "actief", 1: "vorige"}
    lab.m.observe("mso-testlab-html", 2, ok=25, failed=28, found=25)
    assert lab.m.advance() == [{"id": "mso-testlab-html", "version": 2, "state": "quarantaine"},
                               {"id": "mso-testlab-html", "version": 1, "state": "actief"}]
    assert lab.stand("mso-testlab-twee") == {1: "actief"}, "de andere definitie is niet geraakt"
    herstart = U.UpdateManager(U.StateStore())  # nieuwe manager, zelfde database
    assert herstart.definition_for("mso-testlab-html").version == 1
    assert herstart.definition_for("mso-testlab-twee").version == 1
    assert registry.get_row(NZB)["enabled"] and registry.get_row(TOR)["enabled"], "geen indexer is geraakt"

    # databaseherstel: alle nieuwe tabellen (0700-0770) komen exact terug
    insert(db, "direct_indexers", INDEXER)
    for tabel, rij in ROWS.items():
        insert(db, tabel, rij)
    voor = snapshot(db)
    definities = db.fetchall("SELECT key, value FROM system_state WHERE key LIKE 'indexer_definitions:%' ORDER BY key")
    backup = backups.create_backup(actor="test")
    for tabel in ROWS:
        db.execute(f"DELETE FROM {tabel}")  # vaste tabelnamen uit de proef
    db.execute("DELETE FROM direct_indexers")
    db.execute("DELETE FROM system_state WHERE key LIKE 'indexer_definitions:%'")
    backups.restore_backup(backup["id"], "test")
    assert snapshot(db) == voor
    assert db.fetchall("SELECT key, value FROM system_state WHERE key LIKE 'indexer_definitions:%' "
                       "ORDER BY key") == definities
    ORCHESTRATOR.cache.clear()
    # sessies gaan niet mee in een back-up: de zoekdienst wordt hier rechtstreeks aangeroepen
    assert service.search(SearchQuery(q="Expanse", media_category="tv"), actor="test").items
