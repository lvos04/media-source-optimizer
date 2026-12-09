"""Toegangsklasse, adapterkeuze en adresbeleid via het productpad (audit N5: B2, N1 en N2).

De keten is steeds ``registry.save`` (of de indexer-API) → rij in PostgreSQL → ``health.bind``/``context_for`` →
``ctx.fetch``. Alleen het transport is een MOCK: er gaat niets het netwerk op, de adressen zijn gereserveerde
documentatienamen of letterlijke interne adressen die juist geweigerd moeten worden. Niets hiervan bewijst gedrag
tegen een echte indexer of op een echte NAS."""

from __future__ import annotations

import ipaddress
import json
import socket
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from msomocks import newznab as nz
from test_indexer_adapters_protocols import HTML_BODY, HTML_MAP, JSON_BODY, JSON_MAP, RSS, XML_BODY, XML_MAP
from test_indexer_definitions_updater import Lab, inhoud

from mso import security
from mso.domain.release import NormalizedRelease
from mso.features.indexer_definitions import updater as U
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine import health
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.ratelimit import IndexerLimiter
from mso.features.indexers import registry
from mso.features.search.models import SearchQuery, SourceError

PUBLIEK = "https://publiek.example.org"
API = "/api/v1/indexers/direct"
# RFC1918, ULA, loopback, 6to4 en NAT64 (van loopback en van een privé-adres), ipv4-mapped, onbepaald en metadata
INTERN = (
    "http://10.0.0.5/", "http://172.16.0.1/", "http://192.168.1.10:8080/",
    "http://[fd12:3456::1]/",
    "http://127.0.0.1/", "http://[::1]/",
    "http://[2002:7f00:1::]/", "http://[2002:c0a8:101::]/",
    "http://[64:ff9b::7f00:1]/", "http://[64:ff9b::c0a8:101]/",
    "http://[::ffff:10.0.0.1]/", "http://[::]:8080/", "http://0.0.0.0/", "http://169.254.169.254/",
    "http://rebind.example.org/",                      # publieke naam die naar een privé-adres wijst
)
ALTIJD_GEWEIGERD = ("http://[::]:8080/", "http://0.0.0.0/", "http://169.254.169.254/", "http://[fe80::1]/")


def resolver(host: str, port: int) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        return ["10.0.0.7"] if host.startswith("rebind") else ["93.184.216.34"]


def gebonden(slug: str, handler: Any = None) -> tuple[Any, C.AdapterContext, list[str]]:
    """De rij uit de database, gebonden zoals de zoekdienst dat doet; alleen het transport is een MOCK."""
    gezien: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        gezien.append(f"{request.headers['host']}{request.url.path}")
        return handler(request) if handler else httpx.Response(200, content=iter([b"ok"]))

    adapter, ctx = health.bind(rij(slug))
    ctx.breakers, ctx.limiter, ctx.secret_source = Breakers(), IndexerLimiter(), lambda naam: None
    ctx.fetch_options.update(transport=httpx.MockTransport(handle), resolver=resolver)
    return adapter, ctx, gezien


@pytest.fixture()
def zonder_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """De API en de proefknop zoeken de naam van de bron op; hier blijft dat achterwege (geen netwerk)."""
    monkeypatch.setattr(registry, "validate_url", lambda url: security.check_url(url, purpose="indexer",
                                                                                 resolve=False))


def rij(slug: str) -> dict[str, Any]:
    row = registry.get_row(slug)
    assert row is not None
    return row


def geweigerd(ctx: C.AdapterContext, url: str, **kw: Any) -> str:
    with pytest.raises(EngineError) as fout:
        ctx.fetch(url, raise_for_status=False, **kw)
    return fout.value.status


def nieuw(slug: str, **velden: Any) -> dict[str, Any]:
    return registry.save({"kind": "torznab", "label": slug, "url": PUBLIEK, "rate_per_min": 600, **velden}, slug=slug)


# ------------------------------------------------------------------ B2: de klasse wordt opgeslagen en toegepast
def test_publieke_klasse_uit_de_database_weigert_elk_intern_adres_en_interne_downloadlinks(db: Any) -> None:
    """``registry.save`` (K1) → ``context_for`` → ``fetch``: geen enkel intern adres wordt bevraagd, ook niet als
    downloadlink of doorverwijzing uit het antwoord van de bron."""
    nieuw("publiek", access_class="K1")
    assert db.scalar("SELECT access_class FROM direct_indexers WHERE slug='publiek'") == "K1"

    def bron(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/naar-binnen":
            return httpx.Response(302, headers={"location": "https://192.168.1.10/x.torrent"})
        return httpx.Response(200, content=iter([b"ok"]))

    adapter, ctx, gezien = gebonden("publiek", bron)
    assert ctx.access_class == "K1" and adapter is not None
    for url in INTERN:
        assert geweigerd(ctx, url) == "blocked_by_policy", url
    assert gezien == [], "geen enkel verzoek naar een intern adres mag het transport bereiken"

    assert ctx.fetch(PUBLIEK + "/api").status == 200 and gezien == ["publiek.example.org/api"]  # publiek mag wel
    assert geweigerd(ctx, PUBLIEK + "/naar-binnen", max_redirects=3) == "blocked_by_policy"     # redirect naar binnen
    assert gezien == ["publiek.example.org/api", "publiek.example.org/naar-binnen"]
    for link in ("http://192.168.1.10/get.torrent", "http://[fd12:3456::1]/get.torrent", "http://127.0.0.1/x",
                 "http://[2002:c0a8:101::]/x", "http://[64:ff9b::7f00:1]/x", PUBLIEK + "/naar-binnen"):
        release = NormalizedRelease(protocol="torrent", source_id=ctx.source_id, origin="direct", title="Mock.Film",
                                    guid="g", download_url=link)
        with pytest.raises(EngineError) as fout:
            adapter.resolve_download(ctx, release)
        assert fout.value.status == "blocked_by_policy", link
    assert len(gezien) == 3, "alleen de publieke bron zelf is nog één keer bevraagd (de doorverwijzing)"


def test_de_klasse_beslist_niet_de_standaard_en_k7_moet_uitdrukkelijk_zijn(db: Any) -> None:
    """Tegenproef: dezelfde rij mag pas naar het LAN als zij uitdrukkelijk K7 draagt. Zonder klasse schrijft
    ``registry.save`` de strengste publieke klasse, nooit de kolomstandaard K7."""
    assert nieuw("zonder")["access_class"] == "K1"                  # niets meegegeven: K1, niet K7
    _, ctx, gezien = gebonden("zonder")
    assert ctx.access_class == "K1" and geweigerd(ctx, "http://192.168.1.10:8080/") == "blocked_by_policy"
    assert gezien == []

    registry.save({"access_class": "K7"}, slug="zonder")            # de beheerder kiest: eigen dienst op het LAN
    _, ctx, gezien = gebonden("zonder")
    assert ctx.access_class == "K7" and ctx.fetch("http://192.168.1.10:8080/").status == 200
    assert gezien == ["192.168.1.10:8080/"]
    for url in ALTIJD_GEWEIGERD:                                    # ook K7 komt nooit op deze adressen (N1)
        assert geweigerd(ctx, url) == "blocked_by_policy", url
    assert len(gezien) == 1

    registry.save({"access_class": "K4", "label": "Betaald"}, slug="zonder")
    assert gebonden("zonder")[1].access_class == "K4"
    registry.save({"enabled": False}, slug="zonder")                # een gewone wijziging laat de klasse staan
    assert rij("zonder")["access_class"] == "K4"


@pytest.mark.parametrize("klasse", ["K8", "K9", "k1", "", "K1'; DROP TABLE direct_indexers; --"])
def test_k8_en_onbekende_klassen_worden_nooit_opgeslagen(db: Any, klasse: str) -> None:
    if klasse:
        with pytest.raises(ValueError, match="K1 t/m K7"):
            nieuw("fout", access_class=klasse)
        assert registry.get_row("fout") is None
    nieuw("goed", access_class="K2")
    if klasse:
        with pytest.raises(ValueError):
            registry.save({"access_class": klasse}, slug="goed")
    assert rij("goed")["access_class"] == "K2"


def test_handmatig_via_de_api_is_de_klasse_een_keuze_en_k8_kan_niet(admin: Any, db: Any, zonder_dns: None) -> None:
    basis = {"kind": "newznab", "label": "Eigen", "url": "https://eigen.example.org"}
    assert admin.post(API, json={**basis, "access_class": "K8"}).status_code == 422
    assert admin.post(API, json={**basis, "access_class": "K9"}).status_code == 422
    assert db.scalar("SELECT count(*) FROM direct_indexers") == 0
    eigen = admin.post(API, json=basis).json()                      # geen keuze: eigen dienst van de beheerder
    assert eigen["access_class"] == "K7" and eigen["adapter"] == "newznab"
    publiek = admin.post(API, json={**basis, "label": "Publiek", "access_class": "K2"}).json()
    assert publiek["access_class"] == "K2"
    assert db.scalar("SELECT access_class FROM direct_indexers WHERE slug=%s", (publiek["slug"],)) == "K2"
    assert gebonden(publiek["slug"])[1].access_class == "K2"
    gewijzigd = admin.patch(f"{API}/{publiek['slug']}", json={"access_class": "K1"})
    assert gewijzigd.status_code == 200 and gewijzigd.json()["access_class"] == "K1"
    assert admin.patch(f"{API}/{publiek['slug']}", json={"access_class": "K8"}).status_code == 422
    assert rij(publiek["slug"])["access_class"] == "K1"


# ------------------------------------------------------------------ N1: het onbepaalde IPv6-adres
def test_onbepaald_ipv6_adres_is_ook_in_k7_stand_geweigerd() -> None:
    """``[::]`` komt net als ``0.0.0.0`` uit op de eigen machine. Geweigerd in de URL-controle, bij het vastpinnen
    van het adres én in ``ctx.fetch`` van een K7-bron (geen database nodig)."""
    with pytest.raises(security.UnsafeTarget):
        security.check_url("http://[::]:8080/", purpose="indexer")
    for public_only in (False, True):
        with pytest.raises(security.UnsafeTarget):
            security.resolve_pinned("http://[::]:8080/", public_only=public_only, resolver=lambda h, p: ["::"])
    with pytest.raises(security.UnsafeTarget):                      # ook als een naam ernaar wijst
        security.resolve_pinned("http://naam.example.org/", resolver=lambda h, p: ["93.184.216.34", "::"])
    assert security.resolve_pinned("http://naam.example.org/", resolver=lambda h, p: ["192.168.1.20"])
    row = {"slug": "lan", "kind": "newznab", "url": "http://192.168.1.20:5076", "rate_per_min": 60,
           "daily_quota": 0, "access_class": "K7"}
    ctx = health.context_for(row)
    gezien: list[str] = []
    ctx.breakers, ctx.limiter = Breakers(), IndexerLimiter()
    ctx.fetch_options.update(resolver=resolver, transport=httpx.MockTransport(
        lambda r: gezien.append(str(r.url)) or httpx.Response(200, content=iter([b"ok"]))))
    assert ctx.access_class == "K7" and geweigerd(ctx, "http://[::]:8080/") == "blocked_by_policy"
    assert gezien == []
    assert ctx.fetch("http://192.168.1.20:5076/api").status == 200  # tegenproef: het LAN zelf mag in K7


# ------------------------------------------------------------------ N2: alle acht adapters zijn te koppelen
@pytest.fixture()
def definities(monkeypatch: pytest.MonkeyPatch) -> Lab:
    """Een Update Manager met één actieve definitie (geheugenopslag) op de plek van de echte."""
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    monkeypatch.setattr(U, "MANAGER", lab.m)
    return lab


def test_alle_acht_adapters_zijn_via_registry_save_te_koppelen(db: Any, definities: Lab) -> None:
    defn = definities.m.definition_for("mso-testlab-html")
    assert defn is not None
    koppelingen: dict[str, dict[str, Any]] = {
        "newznab": {"kind": "newznab"}, "torznab": {"kind": "torznab"}, "spotweb": {"kind": "spotweb"},
        "rss": {"kind": "torznab", "adapter": "rss"},
        "http_json": {"kind": "torznab", "adapter": "http_json", "mapping": JSON_MAP},
        "http_xml": {"kind": "newznab", "adapter": "http_xml", "mapping": XML_MAP},
        "html": {"kind": "torznab", "adapter": "html", "mapping": HTML_MAP},
        "definition": {"kind": "torznab" if defn.protocol == "torrent" else "newznab", "adapter": "definition",
                       "definition_id": "mso-testlab-html", "url": defn.links[0]},
    }
    assert set(koppelingen) == set(registry.ADAPTER_NAMES) == set(C.ADAPTERS)
    for naam, velden in koppelingen.items():
        slug = naam.replace("_", "-")
        registry.save({"label": naam, "url": PUBLIEK, "access_class": "K1", **velden}, slug=slug)
        row = rij(slug)
        assert registry.adapter_of(row) == naam and registry.public_view(row)["adapter"] == naam
        adapter, ctx, _ = gebonden(slug)
        assert adapter is not None and adapter.name == naam and ctx.access_class == "K1", naam
    assert db.scalar("SELECT definition_id FROM direct_indexers WHERE slug='definition'") == "mso-testlab-html"
    assert db.scalar("SELECT count(*) FROM direct_indexers WHERE adapter IS NOT NULL") == 5

    # en ze werken ook: elk leest het antwoord van zijn bron (MOCK-transport) via de gebonden adapter
    antwoorden = {"http-json": JSON_BODY, "http-xml": XML_BODY, "html": HTML_BODY, "rss": RSS}
    for slug, body in antwoorden.items():
        tekst = body if isinstance(body, bytes) else body.encode()
        adapter, ctx, gezien = gebonden(slug, lambda r, tekst=tekst: httpx.Response(200, content=iter([tekst])))
        page = adapter.rss(ctx, [], 10) if slug == "rss" else adapter.search(ctx, C.SearchQuery(q="mock"))
        assert adapter.parse(page) and gezien and gezien[0].startswith("publiek.example.org"), slug
    adapter, ctx, _ = gebonden("definition", lambda r: httpx.Response(200, content=iter([b"<html></html>"])))
    assert adapter.parse(adapter.search(ctx, C.SearchQuery(q="mock"))) == []   # lege pagina: gelezen, geen fout
    assert adapter.definition is not None and adapter.definition.id == "mso-testlab-html"

    # een gewone wijziging en opgehaalde capabilities laten de veldtoewijzing staan
    registry.save({"enabled": False, "url": "https://verhuisd.example.org"}, slug="http-json")
    registry.store_caps(rij("http-json"), {"server": {"title": "x"}})
    row = rij("http-json")
    assert registry.mapping_of(row) == json.loads(json.dumps(JSON_MAP)) and row["caps"]["server"] == {"title": "x"}
    assert health.bind(row)[0].name == "http_json"


def test_ongeldige_koppeling_wordt_geweigerd_en_niet_opgeslagen(db: Any, definities: Lab) -> None:
    fout: list[dict[str, Any]] = [
        {"adapter": "definition"},                                               # geen definition_id
        {"adapter": "definition", "definition_id": "bestaat-niet"},              # geen actieve definitie
        {"adapter": "http_json"},                                                # geen veldtoewijzing
        {"adapter": "html", "mapping": {"items": "tr", "fields": {"guid": "td"}}},  # ongeldige toewijzing
        {"adapter": "http_xml", "mapping": XML_MAP},                             # usenet-toewijzing op kind torznab
        {"adapter": "bestaat-niet"},
        {"adapter": "newznab"},                                                  # spreekt kind torznab tegen
        {"adapter": "rss", "definition_id": "mso-testlab-html"},                 # definitie zonder die adapter
        {"adapter": "rss", "mapping": JSON_MAP},                                 # toewijzing zonder die adapter
    ]
    for velden in fout:
        with pytest.raises(ValueError):
            nieuw("fout", **velden)
        assert registry.get_row("fout") is None, velden
    # een kanarie of staged-versie telt niet als actieve definitie
    definities.ronde({"mso-testlab-html": (1, inhoud()), "mso-testlab-twee": (1, inhoud("mso-testlab-twee"))})
    definities.m.advance()
    assert definities.stand("mso-testlab-twee") == {1: "canary"}
    with pytest.raises(ValueError, match="actieve definitie"):
        nieuw("fout", adapter="definition", definition_id="mso-testlab-twee")
    assert db.scalar("SELECT count(*) FROM direct_indexers") == 0


def test_adapters_koppelen_via_de_api(admin: Any, viewer: Any, db: Any, definities: Lab,
                                      zonder_dns: None) -> None:
    basis = {"kind": "torznab", "label": "Feed", "url": "https://feed.example.org/rss"}
    feed = admin.post(API, json={**basis, "adapter": "rss", "access_class": "K1"})
    assert feed.status_code == 200 and feed.json()["adapter"] == "rss" and feed.json()["protocol"] == "torrent"
    js = admin.post(API, json={**basis, "label": "Json", "adapter": "http_json", "mapping": JSON_MAP})
    assert js.status_code == 200 and js.json()["adapter"] == "http_json"
    defn = admin.post(API, json={**basis, "label": "Def", "adapter": "definition",
                                 "definition_id": "mso-testlab-html"})
    assert defn.status_code == 200 and defn.json()["definition_id"] == "mso-testlab-html"
    for velden in ({"adapter": "definition"}, {"adapter": "definition", "definition_id": "bestaat-niet"},
                   {"adapter": "http_json"}, {"adapter": "gopher"}, {"adapter": "html", "mapping": {"items": 1}}):
        antwoord = admin.post(API, json={**basis, "label": "Fout", **velden})
        assert antwoord.status_code == 422, velden
    assert viewer.post(API, json={**basis, "adapter": "rss"}).status_code == 403
    assert db.scalar("SELECT count(*) FROM direct_indexers") == 3
    lijst = {i["slug"]: i["adapter"] for i in viewer.get(API).json()["items"]}
    assert sorted(lijst.values()) == ["definition", "http_json", "rss"]
    assert health.bind(rij(js.json()["slug"]))[0].name == "http_json"
    # de proefknop loopt voor deze adapters via de engine, niet via de Newznab-client
    antwoord = admin.patch(f"{API}/{feed.json()['slug']}", json={"adapter": "http_json"})
    assert antwoord.status_code == 422, "http_json zonder veldtoewijzing"
    assert rij(feed.json()["slug"])["adapter"] == "rss"


def test_engine_proef_voor_een_adapter_zonder_newznab_vorm(db: Any, monkeypatch: pytest.MonkeyPatch,
                                                           zonder_dns: None) -> None:
    """``registry.test`` en de periodieke controle gebruiken voor rss/http_json/… de eigen adapter; de
    veldtoewijzing in ``caps`` blijft daarbij staan."""
    nieuw("feed", adapter="rss", access_class="K1")
    echte = health.bind

    def bind(row: dict[str, Any]) -> tuple[Any, Any]:
        adapter, ctx = echte(row)
        ctx.breakers, ctx.limiter = Breakers(), IndexerLimiter()
        ctx.fetch_options.update(resolver=resolver, transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=iter([RSS if isinstance(RSS, bytes) else RSS.encode()]))))
        return adapter, ctx

    monkeypatch.setattr(health, "bind", bind)
    uitslag = registry.test(rij("feed"))
    assert uitslag["ok"] is True and uitslag["status"] == "healthy" and uitslag["message"].startswith("rss:")
    assert registry.engine_only(rij("feed")) and not registry.engine_only(nieuw("gewoon"))


def test_publieke_bron_loopt_nooit_via_de_directe_client(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit N5, R2-1: een K1-rij waarvan de naam naar een RFC1918-adres oplost (poort 9000, pad ``/cgi-bin/luci``).
    De proef, de periodieke controle, ``ensure_caps`` en het oude zoekpad lopen via de engine en doen nul verzoeken.
    De getuige zit onder beide paden: de naamsopvraag (``socket.getaddrinfo``) en ``httpx.Client.send``, waar zowel
    de directe client als de engine doorheen moet. Tegenproef: dezelfde rij als K7 komt wel bij de getuige aan."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.11.12.13", port))])
    verzoeken: list[str] = []

    def send(self: httpx.Client, request: httpx.Request, **kw: Any) -> httpx.Response:
        verzoeken.append(str(request.url))
        return httpx.Response(200, request=request, content=b'<caps><server title="x"/><searching>'
                                                            b'<search available="yes"/></searching></caps>')

    monkeypatch.setattr(httpx.Client, "send", send)
    echte = health.bind

    def bind(row: dict[str, Any], *sleutel: Any) -> tuple[Any, Any]:  # alleen verse tellers; de rest blijft echt
        adapter, ctx = echte(row, *sleutel)
        ctx.breakers, ctx.limiter = Breakers(), IndexerLimiter()
        return adapter, ctx

    monkeypatch.setattr(health, "bind", bind)
    bron = {"kind": "newznab", "label": "Publiek", "url": "http://indexer.example.org:9000",
            "api_path": "/cgi-bin/luci", "enabled": True}
    registry.save({**bron, "access_class": "K1"}, slug="pub")
    assert rij("pub")["access_class"] == "K1" and not registry.engine_only(rij("pub"))

    uitslag = registry.test(rij("pub"))
    assert uitslag["ok"] is False and uitslag["error_status"] == "blocked_by_policy", uitslag
    assert registry.test(rij("pub"), api_key="concept")["error_status"] == "blocked_by_policy"  # proef uit het venster
    klaar = registry.health_job(SimpleNamespace(payload={"force": True}, progress=lambda *a: None))  # type: ignore[arg-type]
    assert klaar == {"checked": 1, "results": {"direct:pub": "blocked_by_policy"}}
    assert registry.ensure_caps(rij("pub")) == {}
    with pytest.raises(SourceError, match="blocked_by_policy"):  # lijst (RSS) op het oude zoekpad
        registry.search(rij("pub"), SearchQuery(), trace_header=None, limit=5)
    try:  # zoekvraag op het oude zoekpad: via de orchestrator, die de bron weigert of overslaat
        assert registry.search(rij("pub"), SearchQuery(q="Dune"), trace_header=None, limit=5) == []
    except SourceError:
        pass
    for zonder_k7 in (rij("pub"), {k: v for k, v in rij("pub").items() if k != "access_class"}):
        with pytest.raises(ValueError, match="K7"):
            registry.client_for(zonder_k7)  # ontbrekende klasse telt als K1
    assert verzoeken == [], "een publieke bron mag via geen enkel pad een intern adres bevragen"

    registry.save({**bron, "label": "Eigen", "access_class": "K7"}, slug="eigen")  # tegenproef: de getuige werkt
    registry.test(rij("eigen"))
    assert len(verzoeken) == 2 and all(v.startswith("http://indexer.example.org:9000/cgi-bin/luci?") for v in verzoeken)


def test_torrent_uit_mock_blijft_werken_voor_een_k7_bron(db: Any) -> None:
    """Tegenproef bij B2: een uitdrukkelijke K7-bron op het LAN haalt zijn downloadlink gewoon op."""
    registry.save({"kind": "torznab", "label": "LAN", "url": "http://192.168.1.20:9117", "access_class": "K7"},
                  slug="lan")
    torrent = nz.torrent_bytes("m", "Mock.Film.2024.1080p.WEB-DL-MOCK")
    adapter, ctx, gezien = gebonden("lan", lambda r: httpx.Response(200, content=iter([torrent])))
    release = NormalizedRelease(protocol="torrent", source_id=ctx.source_id, origin="direct",
                                title="Mock.Film.2024.1080p.WEB-DL-MOCK", guid="g",
                                download_url="http://192.168.1.20:9117/dl/1.torrent")
    assert adapter.resolve_download(ctx, release).body == torrent and gezien == ["192.168.1.20:9117/dl/1.torrent"]
