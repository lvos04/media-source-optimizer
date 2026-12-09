"""Prowlarr Migration Assistant (architectuur §11, dreigingsmodel §4.8, 4.14, 4.15): de volledige overstap in dertien
stappen, een verse installatie zonder Prowlarr, onoverdraagbare indexers, terugval en nul geheimlek.

LET OP: ``MockProwlarr`` hieronder is een MOCK (testdubbel) van de Prowlarr-API. Er draait geen echte Prowlarr en er
gaat niets het netwerk op; ook de native indexers en de back-up zijn nep. Niets hiervan bewijst gedrag van een echte
Prowlarr."""

from __future__ import annotations

import json
import logging
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from mso import settings_registry as sr
from mso import state
from mso.features.indexers import registry
from mso.features.prowlarr_migration import inventory, steps
from mso.vault import get_vault

BASE = "/api/v1/prowlarr-migration"
PROWLARR_URL = "http://prowlarr.example:9696"
PROWLARR_KEY = "PROWLARRKEY-0123456789abcdef"      # synthetisch; gitleaks:allow
INDEXER_KEY = "ONGEMASKEERD-indexersleutel-777"     # Prowlarr-mock geeft hem bewust ongemaskeerd terug
COOKIE = "COOKIE-van-de-tracker-888"
FORK_KEY = "SONARRKEY-van-de-fork-999"
SAB_KEY = "SABKEY-van-de-downloadclient-555"
OWNER_KEY = "EIGENAAR-zelf-ingevoerde-sleutel-42"
SECRETS = (PROWLARR_KEY, INDEXER_KEY, COOKIE, FORK_KEY, SAB_KEY, OWNER_KEY)
TITLES = {1: ["Film.A.2024.1080p", "Film.B.2023.2160p", "Film.C.2022.720p"], 2: ["Serie.S01E01.1080p"],
          3: ["Alleen.Bij.De.Captcha.Tracker.1080p"], 4: ["Anime.Uit.Een.Definitie.720p"]}


def reply(status: int, doc: Any) -> httpx.Response:
    """MOCK-antwoord als stroom, zoals van een echte verbinding (de ophaallaag leest gestreamd)."""
    return httpx.Response(status, content=iter([json.dumps(doc).encode()]))


def f(name: str, value: Any) -> dict[str, Any]:
    return {"name": name, "value": value}


class MockProwlarr:
    """MOCK van Prowlarr API v1 (alleen de leesroutes). Legt elke aanroep vast en weigert zonder sleutel."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.sync_level = "fullSync"
        self.down = False
        self.indexers: list[dict[str, Any]] = [
            {"id": 1, "name": "NZBgeek", "implementation": "Newznab", "definitionName": "nzbgeek",
             "protocol": "usenet", "privacy": "private", "enable": True, "priority": 10, "tags": [2],
             "fields": [f("baseUrl", "https://nzbgeek.example"), f("apiPath", "/api"), f("apiKey", INDEXER_KEY),
                        f("baseSettings.queryLimit", 100)]},
            {"id": 2, "name": "Open Torz", "implementation": "Torznab", "definitionName": "torznab",
             "protocol": "torrent", "privacy": "public", "enable": True, "priority": 25, "tags": [2],
             "fields": [f("baseUrl", "https://torz.example"), f("torrentBaseSettings.minimumSeeders", 5)]},
            {"id": 3, "name": "Captcha Tracker", "implementation": "Cardigann", "definitionName": "captchatracker",
             "protocol": "torrent", "privacy": "private", "enable": True, "priority": 25, "tags": [3],
             "indexerUrls": ["https://captcha.example"], "fields": [f("cookie", COOKIE)]},
            {"id": 4, "name": "Nyaa", "implementation": "Cardigann", "definitionName": "nyaasi",
             "protocol": "torrent", "privacy": "public", "enable": True, "priority": 25, "tags": [1],
             "indexerUrls": ["https://nyaa.example"], "fields": []},
            {"id": 5, "name": "Media Source Optimizer (Newznab)", "implementation": "Newznab", "protocol": "usenet",
             "privacy": "private", "enable": True, "priority": 25, "tags": [],
             "fields": [f("baseUrl", "http://mso.example/newznab"), f("apiKey", "eigen-feed-sleutel")]},
        ]

    def routes(self) -> dict[str, Any]:
        return {
            "system/status": {"version": "1.24.3.4754"},
            "tag": [{"id": 1, "label": "anime"}, {"id": 2, "label": "normal"}, {"id": 3, "label": "flare"}],
            "indexer": self.indexers,
            "applications": [{"id": 1, "name": "MediaGuard · Sonarr", "implementation": "Sonarr",
                              "syncLevel": self.sync_level, "fields": [f("apiKey", FORK_KEY)]}],
            "downloadclient": [{"id": 1, "name": "SABnzbd", "implementation": "Sabnzbd", "protocol": "usenet",
                                "enable": True, "priority": 1, "fields": [f("apiKey", SAB_KEY)]}],
            "indexerproxy": [{"id": 1, "name": "FlareSolverr", "implementation": "FlareSolverr", "tags": [3],
                              "fields": [f("host", "http://flare.example")]}],
            "indexerstats": {"indexers": [{"indexerId": 1, "numberOfQueries": 120, "numberOfGrabs": 7,
                                           "numberOfFailedQueries": 3, "averageResponseTime": 250}]},
            "indexerstatus": [{"indexerId": 4}],
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        self.calls.append((request.method, path))
        if self.down:
            raise httpx.ConnectError("MOCK: Prowlarr staat uit")
        if request.headers.get("X-Api-Key") != PROWLARR_KEY:
            return reply(401, {"error": "Unauthorized"})
        if path == "search":
            pid = int(request.url.params["indexerIds"])
            hit = request.url.params["categories"] == ("2000" if pid != 2 else "5000")
            return reply(200, [{"title": t, "guid": f"g-{t}"} for t in TITLES.get(pid, []) if hit])
        routes = self.routes()
        return reply(200, routes[path]) if path in routes else reply(404, {})


@pytest.fixture()
def prowlarr(monkeypatch: pytest.MonkeyPatch) -> MockProwlarr:
    """Koppelt de MOCK aan de ophaallaag en vervangt back-up, proef en native zoeken door nepfuncties."""
    mock = MockProwlarr()
    real = socket.getaddrinfo

    def resolve(host: Any, port: Any, *a: Any, **kw: Any) -> Any:
        if str(host).endswith(".example"):  # documentatiebereik: er bestaat geen echte host
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.7", port))]
        return real(host, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(inventory, "TRANSPORT", httpx.MockTransport(mock))
    monkeypatch.setattr(steps, "HOOKS", steps.Hooks(
        backup=lambda actor: {"id": 42},
        probe=lambda row: {"ok": True, "status": "healthy", "message": "ok (nep)", "latency_ms": 12},
        native_search=lambda row, q, cat: [{"title": t, "infohash": None} for pid, slug in ((1, "nzbgeek"),
                                           (2, "open-torz")) if row["slug"] == slug
                                           for t in TITLES[pid] if cat == ("movies" if pid == 1 else "tv")]))
    return mock


def stap(c: Any, run: int, n: int, expect: int = 200, **body: Any) -> dict[str, Any]:
    r = c.post(f"{BASE}/{run}/steps/{n}", json=body)
    assert r.status_code == expect, f"stap {n}: {r.status_code} {r.text}"
    return r.json()


def begin(c: Any) -> int:
    r = c.post(f"{BASE}/start", json={"url": PROWLARR_URL, "api_key": PROWLARR_KEY})
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def tot(c: Any, run: int, last: int) -> None:
    """Loop de stappen 1 tot en met ``last`` door met de gewone, goedkeurende invoer."""
    for n in range(1, last + 1):
        if n == 6:
            assert c.post(f"{BASE}/{run}/indexers/1/secret", json={"value": OWNER_KEY}).status_code == 200
        stap(c, run, n, approve=True, accept_gaps=True, finish_observation=True)


# ------------------------------------------------------------------ de volledige overstap
def test_volledige_overstap_in_dertien_stappen(admin: Any, db: Any, manage_mode: None,
                                               prowlarr: MockProwlarr) -> None:
    run = begin(admin)
    assert stap(admin, run, 1)["result"]["controles"][0]["ok"]
    inv = stap(admin, run, 2)["result"]
    assert (inv["backup_id"], inv["indexers"], inv["applications"], inv["download_clients"], inv["proxies"]) == (
        42, 5, 1, 1, 1)
    stap(admin, run, 3)
    preview = admin.get(f"{BASE}/{run}/preview").json()
    assert [p["name"] for p in preview["overdraagbaar"]] == ["NZBgeek", "Open Torz"]
    assert {p["name"]: p["mapping"] for p in preview["niet_overdraagbaar"]} == {
        "Captcha Tracker": "geweigerd", "Nyaa": "blijft_achter", "Media Source Optimizer (Newznab)":
        "eigen_registratie"}
    assert preview["applicaties"]["waarschuwing_dubbele_sync"] and preview["applicaties"]["handleiding"]
    nzb = preview["overdraagbaar"][0]
    assert (nzb["access_class"], nzb["daily_quota"], nzb["sleutel"], nzb["scopes"]) == ("K4", 100, "leeg",
                                                                                        ["normal"])
    assert any("Prioriteit 10" in d for d in nzb["afwijkend"])

    wacht = stap(admin, run, 4)["result"]
    assert [w["name"] for w in wacht["wacht_op_jou"]] == ["NZBgeek"] and wacht["overgenomen_geheimen"] == 0
    assert stap(admin, run, 5)["result"]["aangemaakt_in_proef"] == ["nzbgeek", "open-torz"]
    assert not registry.get_row("nzbgeek")["enabled"], "proef: nog uit voor zoekvragen"
    klassen = {i["slug"]: i["access_class"] for i in db.fetchall("SELECT slug, access_class FROM direct_indexers")}
    assert klassen["nzbgeek"] == nzb["access_class"] == "K4", "de klasse uit de inventaris staat op de rij (B2)"
    assert "K7" not in klassen.values() and "K8" not in klassen.values()

    # zonder sleutel wordt de indexer niet getest; de eigenaar voert hem zelf in en herhaalt de stap
    assert stap(admin, run, 6)["result"]["werkt"] == 1
    assert admin.post(f"{BASE}/{run}/indexers/1/secret", json={"value": OWNER_KEY}).json()["sleutel"] == "ingesteld"
    assert get_vault().get("indexer.nzbgeek.api_key") == OWNER_KEY
    six = stap(admin, run, 6)["result"]
    assert (six["getest"], six["werkt"], six["gaten"]) == (2, 2, ["movies"])
    shadow = admin.get(f"{BASE}/{run}").json()["shadow"]
    films = shadow["rapport"]["per_categorie"]["movies"]
    assert (films["prowlarr"], films["native"], films["gedeeld"], films["alleen_prowlarr"]) == (5, 3, 3, 2)
    assert shadow["rapport"]["per_indexer"][0]["categorieen"]["movies"]["latentie_ms"]["native"] is not None
    assert {d["soort"] for d in shadow["afwijkingen"]} >= {"geweigerd", "blijft_achter", "dekking", "instelling"}

    # poort: zonder uitdrukkelijke goedkeuring, en zonder het accepteren van de gaten, gaat er niets door
    assert "goedkeuring" in stap(admin, run, 7, 409)["detail"]
    assert "afwijkingen" in stap(admin, run, 7, 409, approve=True)["detail"]
    assert "niet aan de beurt" in stap(admin, run, 8, 409)["detail"], "activeren kan niet vóór de goedkeuring"
    stap(admin, run, 7, approve=True, accept_gaps=True)
    assert stap(admin, run, 8)["result"]["geactiveerd"] == ["nzbgeek", "open-torz"]
    assert registry.get_row("nzbgeek")["enabled"] and sr.get("search.prowlarr_enabled") is True

    nine = stap(admin, run, 9)["result"]
    assert [r["soort"] for r in nine["regels"]] == ["Newznab", "Torznab"]
    assert not any("anime" in r["naam"].lower() for r in nine["regels"])
    assert stap(admin, run, 9)["result"]["consumer_id"] == nine["consumer_id"], "herhalen maakt geen tweede afnemer"

    # dubbele sync: MSO leest alleen na en geeft de handleiding; de eigenaar zet het in Prowlarr zelf uit
    assert "Sync Level" in stap(admin, run, 10, 409)["detail"]
    prowlarr.sync_level = "disabled"
    assert stap(admin, run, 10)["result"]["gecontroleerd"]
    eleven = stap(admin, run, 11)["result"]
    assert sr.get("search.prowlarr_enabled") is False
    assert eleven["eigen_registratie_in_prowlarr"] == ["Media Source Optimizer (Newznab)"]

    wachten = stap(admin, run, 12)
    assert wachten["result"]["zelfstandig"] and not wachten["result"]["afgerond"] and wachten["run"]["step"] == 11
    assert stap(admin, run, 12, finish_observation=True)["result"]["afgerond"]
    slot = stap(admin, run, 13)
    assert slot["run"]["status"] == "afgerond" and "nooit" in slot["result"]["advies"]
    assert slot["run"]["verbinding"] == "leeg", "de tijdelijke verbinding is gesloten"
    assert db.scalar("SELECT enabled FROM connectors WHERE id='prowlarr'") is False

    # HARDE EIS: Prowlarr is alleen gelezen en ongewijzigd
    assert {m for m, _ in prowlarr.calls} == {"GET"} and len(prowlarr.indexers) == 5
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='prowlarr_migration.step'") >= 13


def test_onoverdraagbare_indexers_worden_geweigerd_en_nooit_aangemaakt(admin: Any, db: Any, manage_mode: None,
                                                                         prowlarr: MockProwlarr) -> None:
    prowlarr.indexers.append({"id": 6, "name": "Passkey Torz", "implementation": "Torznab", "protocol": "torrent",
                              "privacy": "private", "enable": True, "tags": [],
                              "fields": [f("baseUrl", "https://pk.example/a1b2c3d4e5f6a7b8c9d0e1f2/api")]})
    prowlarr.indexers.append({"id": 7, "name": "Metadata", "implementation": "Newznab", "protocol": "usenet",
                              "privacy": "public", "enable": True, "tags": [],
                              "fields": [f("baseUrl", "http://169.254.169.254")]})
    run = begin(admin)
    tot(admin, run, 5)
    no = {p["name"]: p for p in admin.get(f"{BASE}/{run}/preview").json()["niet_overdraagbaar"]}
    assert no["Captcha Tracker"]["access_class"] == "K8" and "CAPTCHA" in no["Captcha Tracker"]["reden"]
    assert "geheim" in no["Passkey Torz"]["reden"] and "veiligheidscontrole" in no["Metadata"]["reden"]
    assert "a1b2c3d4e5f6a7b8c9d0e1f2" not in json.dumps(admin.get(f"{BASE}/{run}").json())
    assert sorted(r["slug"] for r in registry.list_rows()) == ["nzbgeek", "open-torz"]
    # zonder één werkende native indexer is de overstap niet goed te keuren, ook niet met alles geaccepteerd
    steps.HOOKS.probe = lambda row: {"ok": False, "status": "offline", "message": "geen antwoord"}
    stap(admin, run, 6)
    assert "Geen enkele" in stap(admin, run, 7, 409, approve=True, accept_gaps=True)["detail"]


# ------------------------------------------------------------------ verse installatie zonder Prowlarr
def test_verse_installatie_zonder_prowlarr_heeft_de_assistent_niet_nodig(admin: Any, db: Any) -> None:
    body = admin.get(BASE).json()
    assert body["nodig"] is False and body["migratie"] is None and len(body["stappen"]) == 13
    r = admin.post(f"{BASE}/start", json={})
    assert r.status_code == 409 and "zonder Prowlarr" in r.json()["detail"]
    assert db.scalar("SELECT count(*) FROM prowlarr_migrations") == 0
    assert steps._observing() is False
    # niets buiten dit pakket hangt van de assistent af
    root = Path(steps.__file__).resolve().parents[2]
    users = [p for p in root.rglob("*.py") if "prowlarr_migration" not in p.parts
             and "prowlarr_migration" in p.read_text(encoding="utf-8")]
    assert users == []


# ------------------------------------------------------------------ terugval
def test_terugval_herstelt_de_oorspronkelijke_inrichting(admin: Any, db: Any, manage_mode: None,
                                                         prowlarr: MockProwlarr) -> None:
    db.execute("UPDATE connectors SET url=%s, enabled=true WHERE id='prowlarr'", (PROWLARR_URL,))
    get_vault().set("connector.prowlarr.api_key", PROWLARR_KEY)
    registry.save({"kind": "torznab", "label": "Eigen torz", "url": "https://torz.example", "enabled": True},
                  slug="eigen", api_key="eigen-sleutel-blijft")
    voor = db.fetchall("SELECT slug, enabled, url FROM direct_indexers ORDER BY slug")
    r = admin.post(f"{BASE}/start", json={})  # gebruikt de bestaande koppeling
    run = int(r.json()["id"])
    prowlarr.sync_level = "disabled"
    tot(admin, run, 13)
    assert registry.get_row("nzbgeek")["enabled"] and sr.get("search.prowlarr_enabled") is False
    assert db.scalar("SELECT count(*) FROM newznab_consumers") == 1

    out = admin.post(f"{BASE}/{run}/rollback", json={"reason": "toch terug"})
    assert out.status_code == 200, out.text
    assert out.json()["run"]["status"] == "teruggedraaid" and out.json()["result"]["prowlarr_gewijzigd"] is False
    assert db.fetchall("SELECT slug, enabled, url FROM direct_indexers ORDER BY slug") == voor
    assert get_vault().get("indexer.eigen.api_key") == "eigen-sleutel-blijft", "bestaande indexer ongemoeid"
    assert not get_vault().has("indexer.nzbgeek.api_key") and not get_vault().names("prowlarr_migration.")
    assert sr.get("search.prowlarr_enabled") is True
    assert db.scalar("SELECT enabled FROM connectors WHERE id='prowlarr'") is True
    assert db.scalar("SELECT count(*) FROM newznab_consumers") == 0
    assert any("MediaGuard" in t for t in out.json()["result"]["voor_de_eigenaar"])
    assert admin.post(f"{BASE}/{run}/rollback", json={"reason": "nog eens"}).status_code == 409
    assert {m for m, _ in prowlarr.calls} == {"GET"}
    assert begin(admin) > run, "na een terugval kan een nieuwe migratie starten"


def test_terugval_halverwege_en_bewaren_van_indexers(admin: Any, db: Any, manage_mode: None,
                                                     prowlarr: MockProwlarr) -> None:
    run = begin(admin)
    tot(admin, run, 8)
    out = admin.post(f"{BASE}/{run}/rollback", json={"reason": "proef", "keep_indexers": True}).json()
    assert [r["enabled"] for r in registry.list_rows()] == [False, False], "bewaard maar uit"
    assert "Indexer nzbgeek uitgezet (bewaard)" in out["result"]["teruggezet"]


def test_automatische_terugval_in_de_observatie_zet_prowlarr_weer_als_bron(admin: Any, db: Any, manage_mode: None,
                                                                           prowlarr: MockProwlarr) -> None:
    run = begin(admin)
    prowlarr.sync_level = "disabled"
    tot(admin, run, 11)
    steps.HOOKS.probe = lambda row: {"ok": False, "status": "offline", "message": "geen antwoord"}
    assert steps._observing()
    out = steps.observe_job(None)  # type: ignore[arg-type]  # de periodieke taak
    assert out["teruggevallen"] and sr.get("search.prowlarr_enabled") is True
    assert steps.get(run)["step"] == 8 and registry.get_row("nzbgeek")["enabled"], "alleen MSO-intern teruggezet"
    assert "niet aan de beurt" in stap(admin, run, 13, 409)["detail"]


def test_prowlarr_uit_tijdens_stap_10_vraagt_bevestiging(admin: Any, manage_mode: None,
                                                         prowlarr: MockProwlarr) -> None:
    run = begin(admin)
    tot(admin, run, 9)
    prowlarr.down = True
    detail = stap(admin, run, 10, 502)["detail"]
    assert "niet te lezen" in detail and PROWLARR_KEY not in detail and "prowlarr.example" in detail
    assert stap(admin, run, 10, prowlarr_stopped=True)["result"]["bevestigd_door_eigenaar"]


# ------------------------------------------------------------------ nul geheimlek
def test_geen_geheim_in_antwoorden_database_audit_of_logs(admin: Any, db: Any, manage_mode: None,
                                                          prowlarr: MockProwlarr, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    run = begin(admin)
    prowlarr.sync_level = "disabled"
    for n in range(1, 14):
        if n == 6:
            seen.append(admin.post(f"{BASE}/{run}/indexers/1/secret", json={"value": OWNER_KEY}).text)
        seen.append(json.dumps(stap(admin, run, n, approve=True, accept_gaps=True, finish_observation=True)))
        seen += [admin.get(f"{BASE}/{run}").text, admin.get(BASE).text]
        if n >= 3:
            seen.append(admin.get(f"{BASE}/{run}/preview").text)
    seen.append(admin.post(f"{BASE}/{run}/steps/99", json={}).text)
    seen.append(admin.post(f"{BASE}/start", json={"url": PROWLARR_URL, "api_key": "FOUT-" + PROWLARR_KEY}).text)
    seen.append(admin.post(f"{BASE}/{run}/rollback", json={"reason": "lektest"}).text)
    for table in ("prowlarr_migrations", "audit_log", "direct_indexers", "sources", "settings", "jobs",
                  "newznab_consumers"):
        seen.append(json.dumps(db.fetchall(f"SELECT to_jsonb(t) AS r FROM {table} t"), default=str))
    seen.append(caplog.text)
    blob = "\n".join(seen)
    for secret in SECRETS:
        assert secret not in blob, f"geheim gelekt: {secret[:6]}…"
    assert "prowlarr_migration.step" in blob and "NZBgeek" in blob, "de controle keek naar echte inhoud"
    # de enige plek waar de Prowlarr-sleutel stond is de kluis, en daar is hij na afloop weg
    assert not get_vault().has(inventory.vault_name(run))


def test_foute_sleutel_geeft_een_nette_fout_zonder_sleutel(admin: Any, manage_mode: None,
                                                           prowlarr: MockProwlarr) -> None:
    r = admin.post(f"{BASE}/start", json={"url": PROWLARR_URL, "api_key": "verkeerd-" + PROWLARR_KEY})
    detail = stap(admin, int(r.json()["id"]), 1, 409)["detail"]
    assert "weigert de API-sleutel" in detail and PROWLARR_KEY not in detail


# ------------------------------------------------------------------ toegang, CSRF, modus, noodrem
def test_alleen_een_beheerder_en_nooit_zonder_csrf(client: Any, viewer: Any, operator: Any, admin: Any,
                                                   db: Any) -> None:
    posts = [f"{BASE}/start", f"{BASE}/1/steps/1", f"{BASE}/1/indexers/1/secret", f"{BASE}/1/rollback"]
    gets = [BASE, f"{BASE}/1", f"{BASE}/1/preview"]
    for path in gets:
        assert client.get(path).status_code == 401, path
        assert viewer.get(path).status_code == 403 and operator.get(path).status_code == 403, path
    for path in posts:
        assert client.post(path, json={}).status_code == 401, path
        assert viewer.post(path, json={}).status_code == 403 and operator.post(path, json={}).status_code == 403
        assert admin.post(path, json={}, headers={"X-CSRF-Token": ""}).status_code == 403, path
    assert db.scalar("SELECT count(*) FROM prowlarr_migrations") == 0


def test_get_wijzigt_niets(admin: Any, db: Any, manage_mode: None, prowlarr: MockProwlarr,
                           database_bytes: Any) -> None:
    run = begin(admin)
    tot(admin, run, 6)
    calls = len(prowlarr.calls)
    before = database_bytes(db)
    for path in (BASE, f"{BASE}/{run}", f"{BASE}/{run}/preview"):
        assert admin.get(path).status_code == 200
    after = database_bytes(db)
    assert {k: v for k, v in after.items() if k != "sessions"} == {k: v for k, v in before.items() if k != "sessions"}
    assert len(prowlarr.calls) == calls, "lezen van de stand raakt Prowlarr niet"


def test_alleen_lezen_en_noodrem_stoppen_de_stappen(admin: Any, db: Any, prowlarr: MockProwlarr) -> None:
    run = begin(admin)
    assert "Beheermodus" in stap(admin, run, 1, 409)["detail"]
    state.set_state("mode", "manage")
    tot(admin, run, 4)
    state.set_state("mode", "read_only")
    assert "alleen-lezen" in stap(admin, run, 5, 409)["detail"] and registry.list_rows() == []
    state.set_state("mode", "manage")
    state.set_state(state.HOLD_KEY, {"active": True, "reason": "test"})
    assert "noodrem" in stap(admin, run, 5, 409)["detail"] and registry.list_rows() == []
    assert stap(admin, run, 7, 409)["detail"].startswith("Stap 7 is nu niet aan de beurt")
    assert admin.post(f"{BASE}/start", json={"url": PROWLARR_URL, "api_key": PROWLARR_KEY}).status_code == 409
