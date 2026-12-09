"""S6: routes onder ``/api/v1/search-orchestrator`` tegen de echte testdatabase: aanmelding, rollen, CSRF, audit,
geen wijziging via GET, en een zoekproef door de hele keten (adaptercontract van S1 → planner → uitslag)."""

from __future__ import annotations

from typing import Any

import pytest

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.breaker import BREAKERS
from mso.features.indexer_engine.contract import (
    ADAPTERS,
    Adapter,
    AuthSpec,
    Capabilities,
    ConfigSchema,
    HealthResult,
    RawPage,
)
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.ratelimit import LIMITER
from mso.features.search_orchestrator import sources
from mso.features.search_orchestrator.service import ORCHESTRATOR

BASE = "/api/v1/search-orchestrator"
READS = ["", "/profiles", "/budget", "/cache"]
SEEN: list[tuple[str, Any]] = []


class NepAdapter(Adapter):
    """Adapter zonder netwerk: het antwoord hangt af van de slug van de indexer."""

    name = "newznab"

    def config_schema(self) -> ConfigSchema:
        return ConfigSchema()

    def auth_spec(self) -> AuthSpec:
        return AuthSpec()

    def capabilities(self, ctx: Any) -> Capabilities:
        return Capabilities()

    def health(self, ctx: Any) -> HealthResult:
        return HealthResult("ok")

    def search(self, ctx: Any, query: Any) -> RawPage:
        SEEN.append((ctx.source_id, query))
        if ctx.config.slug == "stuk":
            raise EngineError("unavailable", "Verbinding mislukt")
        return RawPage(ctx.source_id, ctx.config.slug.encode())

    def parse(self, raw: RawPage) -> list[NormalizedRelease]:
        slug = raw.body.decode()
        return [NormalizedRelease(protocol="usenet", source_id=raw.source_id, origin="direct",
                                  title=f"De.Film.2020.1080p.{slug}", guid=f"g-{slug}", imdb_id="tt0133093",
                                  download_url="https://indexer.example/get?apikey=GEHEIM")]

    def resolve_download(self, ctx: Any, release: Any) -> Any:
        raise EngineError("error", "niet in deze test")


@pytest.fixture(autouse=True)
def clean() -> Any:
    def reset() -> None:
        BREAKERS.clear()
        LIMITER.reset()
        ORCHESTRATOR.cache.clear()
        sources.reset()
        SEEN.clear()
    reset()
    yield
    reset()


def add_indexer(db: Any, slug: str, kind: str = "newznab", **kw: Any) -> None:
    cols = {"slug": slug, "kind": kind, "label": slug.capitalize(), "url": f"https://{slug}.example", **kw}
    db.execute(f"INSERT INTO direct_indexers({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
               tuple(cols.values()))


def test_zonder_aanmelding_401(client: Any) -> None:
    for path in READS:
        assert client.get(BASE + path).status_code == 401, path
    assert client.post(BASE + "/trial-search", json={"q": "x"}).status_code == 401
    assert client.post(BASE + "/cache/clear").status_code == 401


def test_rollen_viewer_leest_operator_zoekt_beheerder_leegt(viewer: Any, operator: Any, admin: Any) -> None:
    body = viewer.get(BASE + "/profiles").json()
    assert body["default"] == "gebalanceerd" and len(body["items"]) == 7
    assert {p["key"] for p in body["items"]} >= {"snelste_resultaat", "herstelzoekopdracht"}
    status = viewer.get(BASE).json()
    assert {"concurrency", "cache", "budget", "recovery_running"} <= set(status)
    assert "not_awaited" in status["statuses"] and status["concurrency"]["max"] == 16
    assert viewer.get(BASE + "/budget").json()["profiles"]["gebalanceerd"]["max_requests"] == 12
    assert viewer.get(BASE + "/cache").json()["max_entries"] == 256
    assert viewer.post(BASE + "/trial-search", json={"q": "x"}).status_code == 403
    assert viewer.post(BASE + "/cache/clear").status_code == 403
    assert operator.post(BASE + "/cache/clear").status_code == 403
    assert operator.post(BASE + "/trial-search", json={"q": "x", "dry_run": True}).status_code == 200
    assert admin.post(BASE + "/cache/clear").json() == {"removed": 0}


def test_muterende_routes_eisen_het_csrf_token(admin: Any, db: Any) -> None:
    for path, body in (("/trial-search", {"q": "x"}), ("/cache/clear", None)):
        assert admin.post(BASE + path, json=body, headers={"X-CSRF-Token": ""}).status_code == 403, path
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action LIKE 'search_orchestrator.%%'") == 0


def test_get_wijzigt_niets(viewer: Any, db: Any, database_bytes: Any) -> None:
    add_indexer(db, "alfa")
    viewer.get(BASE)
    before = database_bytes(db)
    for path in READS:
        assert viewer.get(BASE + path).status_code == 200
    after = database_bytes(db)
    assert [t for t in before if before[t] != after[t] and t != "sessions"] == []


def test_plan_zonder_adapter_meldt_dat_eerlijk_en_bevraagt_niets(operator: Any, db: Any, database_bytes: Any,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(ADAPTERS, "newznab", raising=False)
    add_indexer(db, "alfa")
    add_indexer(db, "uit", enabled=False)
    operator.get(BASE)
    before = database_bytes(db)
    r = operator.post(BASE + "/trial-search", json={"kind": "movie", "q": "De Film", "dry_run": True})
    assert r.status_code == 200 and r.json()["dry_run"] is True
    plan = r.json()["plan"]
    skipped = {s["source_id"]: s for s in plan["skipped"]}
    assert plan["rounds"] == [] and "Geen adapter" in skipped["direct:alfa"]["message"]
    assert skipped["direct:alfa"]["status"] == "skipped_scope" and "eigen keuze" in skipped["direct:uit"]["message"]
    after = database_bytes(db)
    assert [t for t in before if before[t] != after[t] and t != "sessions"] == [], "een plan schrijft niets"
    # zonder dry_run is het antwoord even eerlijk: geen bron, geen resultaten
    body = operator.post(BASE + "/trial-search", json={"kind": "movie", "q": "De Film"}).json()
    assert body["items"] == [] and body["budget"]["requests"]["used"] == 0 and not body["sufficient"]


def test_zoekproef_door_de_hele_keten(operator: Any, viewer: Any, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(ADAPTERS, "newznab", NepAdapter)
    monkeypatch.delitem(ADAPTERS, "torznab", raising=False)
    add_indexer(db, "alfa", caps='{"searching": {"movie-search": {"available": true, "params": ["q", "imdbid"]}, '
                                 '"search": {"available": true, "params": ["q"]}}}')
    add_indexer(db, "beta")
    add_indexer(db, "stuk")
    add_indexer(db, "dubbel", url="https://beta.example")       # zelfde bovenstroomse bron als beta
    add_indexer(db, "anime", scopes=["anime"])
    add_indexer(db, "tor", kind="torznab")                       # geen adapter voor deze soort aangemeld
    body = {"profile": "maximale_dekking", "kind": "movie", "q": "De Film", "year": 2020, "imdb_id": "133093",
            "media_category": "movies"}
    r = operator.post(BASE + "/trial-search", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    rep = {s["source_id"]: s for s in out["sources"]}
    assert {k: v["status"] for k, v in rep.items()} == {
        "direct:alfa": "ok", "direct:beta": "ok", "direct:stuk": "unavailable", "direct:dubbel": "skipped_cycle",
        "direct:anime": "skipped_scope", "direct:tor": "skipped_scope"}
    assert rep["direct:alfa"]["match_basis"] == "id" and rep["direct:beta"]["match_basis"] == "titel_jaar"
    sent = dict(SEEN)
    assert sent["direct:alfa"].imdb_id == "tt0133093" and sent["direct:alfa"].q == ""
    assert sent["direct:beta"].imdb_id is None and sent["direct:beta"].q == "De Film 2020"
    assert len(SEEN) == 3 and out["budget"]["requests"]["used"] == 3
    assert sorted(i["title"] for i in out["items"]) == ["De.Film.2020.1080p.alfa", "De.Film.2020.1080p.beta"]
    assert "GEHEIM" not in r.text and "download_url" not in out["items"][0]
    assert out["decision_owner"] == "mediaguard" and out["cached"] is False and out["profile"] == "maximale_dekking"
    row = db.fetchone("SELECT actor, summary, detail FROM audit_log WHERE action='search_orchestrator.trial_search'")
    assert row["actor"] == "operator" and "maximale_dekking" in row["summary"]
    assert "De Film" not in str(row), "de zoektekst hoort niet in het auditlog"
    # dezelfde vraag komt uit de cache; de status laat verbruik en cache zien
    assert operator.post(BASE + "/trial-search", json=body).json()["cached"] is True and len(SEEN) == 3
    status = viewer.get(BASE).json()
    assert status["cache"]["hits"] >= 1 and status["budget"]["per_profile"]["maximale_dekking"]["requests"] >= 3
    # een resultaat met een ander id dan gevraagd wordt verworpen
    out = operator.post(BASE + "/trial-search", json={**body, "imdb_id": "tt0234215"}).json()
    assert out["items"] == [] and {s["source_id"]: s["rejected"] for s in out["sources"]}["direct:alfa"] == 1


def test_ongeldige_zoekproef_wordt_geweigerd(operator: Any) -> None:
    for body in ({"q": "x", "profile": "bestaat_niet"}, {"q": "x", "imdb_id": "geen-id"}, {"q": "x", "tmdb_id": -1},
                 {"q": "x", "kind": "rss"}, {"q": "x", "limit": 0}, {"q": "x" * 301},
                 {"q": "x", "profile": "herstelzoekopdracht"}):
        assert operator.post(BASE + "/trial-search", json=body).status_code == 422, body
    r = operator.post(BASE + "/trial-search", json={"q": "x", "profile": "herstelzoekopdracht", "dry_run": True})
    assert r.status_code == 200, "het plan van een herstelzoekopdracht is wel te bekijken"


def test_zoekproef_heeft_een_eigen_limiet_per_persoon(operator: Any) -> None:
    codes = [operator.post(BASE + "/trial-search", json={"q": "x", "dry_run": True}).status_code for _ in range(8)]
    assert codes == [200] * 6 + [429] * 2
