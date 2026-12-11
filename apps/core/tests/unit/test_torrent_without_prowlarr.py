"""Torrentbronnen volledig zonder Prowlarr (MSO 1.7.2): de vijf meegeleverde definities, installeren via de API,
ontdekking van de zes open torrentbronnen, zoeken en de Torznab-feed, de Prowlarr-migratie en de knop 'Testen'.

LET OP: ALLES HIER IS MOCK. Elke bron is een nepantwoord in dit proces (``MOCK_BRONNEN``) via een
``httpx.MockTransport``; ook de naamresolutie is nep (``nep_dns``): een onbekende naam faalt, er gaat geen enkel
verzoek het netwerk op. Prowlarr is de ``MockProwlarr`` uit ``test_prowlarr_migration_flow``. De database is een
echte PostgreSQL van de testomgeving. Niets hiervan bewijst gedrag tegen de echte bronnen, die hun vorm kunnen
wijzigen, of op een echte TrueNAS.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest
from msomocks import newznab as nz
from slice_a_helpers import search
from test_indexer_adapters_protocols import make_ctx, resolver, via
from test_prowlarr_migration_flow import BASE as MIGRATIE
from test_prowlarr_migration_flow import (  # noqa: F401  (``prowlarr`` is de MOCK-fixture)
    MockProwlarr,
    begin,
    f,
    prowlarr,
    tot,
)
from test_prowlarr_replacement_e2e import bronnen, feed_sleutel, proef_via_engine, titels

from mso import settings_registry as sr
from mso.features.discovery import bundled, catalog, workflow
from mso.features.indexer_definitions import bundled as definities
from mso.features.indexer_definitions import interpreter, parser
from mso.features.indexer_definitions import updater as U
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine import health
from mso.features.indexer_engine.adapters.definition import DefinitionAdapter
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexers import registry
from mso.features.newznab_server import readiness
from mso.features.search import service
from mso.features.search_orchestrator import matching
from mso.features.search_orchestrator.models import Indexer, SearchRequest
from mso.security import limiter
from mso.vault import get_vault

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie" / "yaml"
TORRENT = nz.torrent_bytes("x", "MOCK.Frieren.05.1080p")
# nep-infohashes (40 tekens hex); die van Nyaa hoort bij het nep-.torrent, anders weigert de releasepoort terecht
INFOHASH = hashlib.sha1(TORRENT[TORRENT.index(b"4:info") + 6:-1], usedforsecurity=False).hexdigest()  # BitTorrent v1
H = {n: format(n, "x") * 40 for n in range(1, 8)} | {1: INFOHASH}

# ------------------------------------------------------------------ MOCK-antwoorden, per host
NYAA_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:atom="http://www.w3.org/2005/Atom" xmlns:nyaa="https://nyaa.si/xmlns/nyaa" version="2.0"><channel>
<title>Nyaa (MOCK)</title>
<item><title>[MOCK] Frieren - 05 (1080p) [AAAA0001].mkv</title>
 <link>https://nyaa.si/download/1000001.torrent</link><guid isPermaLink="true">https://nyaa.si/view/1000001</guid>
 <pubDate>Fri, 06 Dec 2026 12:00:00 +0000</pubDate><nyaa:seeders>120</nyaa:seeders><nyaa:leechers>4</nyaa:leechers>
 <nyaa:downloads>900</nyaa:downloads><nyaa:infoHash>{H[1]}</nyaa:infoHash><nyaa:categoryId>1_2</nyaa:categoryId>
 <nyaa:size>1.4 GiB</nyaa:size></item>
</channel></rss>"""
SUBSPLEASE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:subsplease="https://subsplease.org/rss" version="2.0"><channel><title>SubsPlease RSS (MOCK)</title>
<item><title>[SubsPlease] Frieren - 06 (1080p) [AAAA0002].mkv</title>
 <link>magnet:?xt=urn:btih:{H[2]}&amp;dn=Frieren</link><guid isPermaLink="false">AAAA0002</guid>
 <pubDate>Sat, 07 Dec 2026 15:30:00 +0000</pubDate><subsplease:size>1.39 GiB</subsplease:size></item>
</channel></rss>"""
EZTV_JSON = json.dumps({"torrents_count": 1, "torrents": [{
    "id": 1, "hash": H[3], "title": "The Expanse S02E05 1080p WEB h264-MOCK", "imdb_id": "3230854",
    "episode_url": "https://eztvx.to/ep/1/the-expanse-s02e05/", "torrent_url": "https://elders.invalid/x.torrent",
    "magnet_url": f"magnet:?xt=urn:btih:{H[3]}&dn=The+Expanse", "seeds": 50, "peers": 3,
    "date_released_unix": 1765000000, "size_bytes": "1500000000"}]})
TORRENTS_CSV_JSON = json.dumps({"torrents": [{
    "infohash": H[4], "name": "MOCK.Dune.Part.Two.2024.1080p.WEB-DL", "size_bytes": 2400000000,
    "created_unix": 1765000000, "seeders": 300, "leechers": 20, "completed": 5000}], "next": None})
YTS_JSON = json.dumps({"status": "ok", "data": {"movie_count": 1, "movies": [{
    "id": 1, "url": "https://yts.mx/movies/dune-part-two-2024", "imdb_code": "tt15239678",
    "title_long": "Dune: Part Two (2024)", "torrents": [{
        "hash": H[5].upper(), "quality": "1080p", "seeds": 300, "peers": 20, "size_bytes": 2400000000,
        "date_uploaded_unix": 1765000000}]}]}})
RSS_XML = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>Eigen feed (MOCK)</title>
<item><title>MOCK.The.Expanse.S02E05.720p-RSS</title><link>magnet:?xt=urn:btih:{H[6]}&amp;dn=x</link>
 <guid>rss-1</guid><category>TV</category></item></channel></rss>"""
XML, JS = "application/rss+xml", "application/json"
MOCK_BRONNEN: dict[str, dict[str, tuple[bytes | str, str]]] = {  # host → pad → (inhoud, soort)
    "nyaa.si": {"/": (NYAA_XML, XML), "/download/1000001.torrent": (TORRENT, "application/x-bittorrent")},
    "subsplease.org": {"/rss/": (SUBSPLEASE_XML, XML)},
    "eztvx.to": {"/api/get-torrents": (EZTV_JSON, JS)},
    "torrents-csv.com": {"/service/search": (TORRENTS_CSV_JSON, JS)},
    "yts.mx": {"/api/v2/list_movies.json": (YTS_JSON, JS)},
    "feed.rss-proef.example": {"/rss": (RSS_XML, XML)},
}
ANIMETOSHO = "feed.animetosho.org"  # Torznab: de Newznab/Torznab-simulator uit ``msomocks``
NEP_ADRES = "93.184.216.34"


class Bronnen:
    """MOCK-transport per host. ``seen`` = elk verzoek (host + pad + query)."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.torznab = via(nz.create_app(apikey=None, protocol="torrent"))  # type: ignore[arg-type]

    def transport(self, host: str) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            host_nu = request.headers.get("host") or host  # de ophaallaag pint het adres; de naam staat in Host
            self.seen.append(f"{host_nu}{request.url.path}?{request.url.query.decode()}")
            if host_nu == ANIMETOSHO:
                return self.torznab.handle_request(request)
            body, soort = MOCK_BRONNEN.get(host_nu, {}).get(request.url.path, ("niet gevonden", "text/plain"))
            status = 404 if soort == "text/plain" else 200
            data = body.encode() if isinstance(body, str) else body
            return httpx.Response(status, headers={"content-type": soort}, content=iter([data]))

        return httpx.MockTransport(handle)


@pytest.fixture(autouse=True)
def nep_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """MOCK-naamresolutie: de bronnen hieronder wijzen naar een vast publiek adres, elke andere naam faalt.
    Zo resolvet ook de adrescontrole bij opslaan (``check_url``) nooit echt."""
    bekend, echt = {*MOCK_BRONNEN, ANIMETOSHO}, socket.getaddrinfo

    def resolve(host: Any, port: Any, *a: Any, **kw: Any) -> Any:
        try:
            adres = str(ipaddress.ip_address(str(host).strip("[]")))
        except ValueError:
            if str(host) == "localhost":  # de database van de testomgeving
                return echt(host, port, *a, **kw)
            if str(host) not in bekend and not str(host).endswith(".example"):
                raise socket.gaierror(f"MOCK: {host} bestaat hier niet") from None
            adres = "198.51.100.7" if str(host).endswith(".example") else NEP_ADRES
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (adres, port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@pytest.fixture()
def bron(monkeypatch: pytest.MonkeyPatch, app: Any) -> Bronnen:
    """Bindt elke indexer van de engine aan de MOCK-bronnen; Prowlarr als zoekbron is verboden."""
    out = Bronnen()
    echte_bind = health.bind

    def bind(row: dict[str, Any], *a: Any) -> tuple[Any, Any]:
        adapter, ctx = echte_bind(row, *a)
        ctx.fetch_options.update(transport=out.transport(urlsplit(row["url"]).hostname or ""), resolver=resolver)
        return adapter, ctx

    def verboden(*a: Any, **k: Any) -> Any:
        raise AssertionError("MOCK: Prowlarr mag niet bevraagd worden")

    monkeypatch.setattr(health, "bind", bind)
    monkeypatch.setattr(service, "_search_prowlarr", verboden)
    monkeypatch.setattr(service, "_prowlarr_with_retry", verboden)
    return out


def bundel() -> None:
    """Meegeleverde definities (Update Manager) en catalogus laden, zoals bij de start en de ontdekking."""
    U.ensure_bundled()
    catalog.load_bundled()


# ------------------------------------------------------------------ 1. de vijf definities, los
def ctx_voor(def_id: str, url: str) -> tuple[C.AdapterContext, Bronnen]:
    mock = Bronnen()
    ctx, _ = make_ctx(mock.transport(urlsplit(url).hostname or ""), options={"definition_id": def_id},
                      access_class="K1", slug=def_id, url=url, secrets={})
    return ctx, mock


@pytest.mark.parametrize(("def_id", "url", "titel", "magnet_uit_infohash"), [
    ("nyaa-si", "https://nyaa.si", "[MOCK] Frieren - 05 (1080p) [AAAA0001].mkv", False),
    ("subsplease-rss", "https://subsplease.org", "[SubsPlease] Frieren - 06 (1080p) [AAAA0002].mkv", False),
    ("eztv-api", "https://eztvx.to", "The Expanse S02E05 1080p WEB h264-MOCK", False),
    ("torrents-csv", "https://torrents-csv.com", "MOCK.Dune.Part.Two.2024.1080p.WEB-DL", True),
    ("yts-api", "https://yts.mx", "Dune: Part Two (2024)", True),
])
def test_meegeleverde_definities_lezen_mock_antwoorden(def_id: str, url: str, titel: str,
                                                       magnet_uit_infohash: bool) -> None:
    """MOCK. Keuring (parse + compat), verzoek, uitlezen, RSS zonder zoekterm en de download (magnet)."""
    _, tekst = definities.DEFINITIONS[def_id]
    defn = parser.parse(tekst.encode())
    U.compat(defn)
    assert defn.protocol == "torrent" and defn.login is None and urlsplit(url).hostname in defn.hosts
    adres, _, hosts = interpreter.build_request(defn, url, C.SearchQuery(q="Frieren"), {}, "K1")
    assert urlsplit(adres).hostname in hosts

    adapter = DefinitionAdapter(defn)
    ctx, mock = ctx_voor(def_id, url)
    caps = adapter.capabilities(ctx)
    assert caps.rss is True
    gevonden = adapter.parse(adapter.rss(ctx, [], 50))
    assert [r.title for r in gevonden] == [titel] and mock.seen[0].startswith(urlsplit(url).hostname or "?")
    release = gevonden[0]
    assert release.protocol == "torrent" and release.infohash_v1 and release.size_bytes and release.seeders != 0
    if magnet_uit_infohash:  # de bron geeft alleen een infohash: MSO maakt er de standaard-magnet van
        assert release.extra["magnet"].startswith(f"magnet:?xt=urn:btih:{release.infohash_v1}&dn=")
    opgehaald = adapter.resolve_download(ctx, release)
    assert opgehaald.kind in ("magnet", "torrent")
    assert adapter.health(ctx).status == "ok"


def test_imdb_en_lege_zoekterm_in_de_definities() -> None:
    """MOCK-loos: alleen het verzoek. EZTV vraagt het IMDb-nummer zonder 'tt'; Torrents-CSV zonder term 1080p."""
    eztv = parser.parse(definities.EZTV.encode())
    _, params, _ = interpreter.build_request(eztv, "https://eztvx.to", C.SearchQuery(imdb_id="tt0944947"), {}, "K1")
    assert params["imdb_id"] == "0944947"
    csv = parser.parse(definities.TORRENTS_CSV.encode())
    _, params, _ = interpreter.build_request(csv, "https://torrents-csv.com", C.SearchQuery(), {}, "K1")
    assert params["q"] == "1080p"


@pytest.mark.parametrize(("def_id", "url", "veld"), [
    ("nyaa-si", "https://nyaa.si", "q"),
    ("torrents-csv", "https://torrents-csv.com", "q"),
    ("yts-api", "https://yts.mx", "query_term"),
])
def test_zoekterm_komt_echt_bij_de_bron_aan(def_id: str, url: str, veld: str) -> None:
    """MOCK. De zoekterm staat in het verzoek dat de MOCK-bron ontvangt (niet alleen in het opgebouwde verzoek)."""
    defn = parser.parse(definities.DEFINITIONS[def_id][1].encode())
    adapter = DefinitionAdapter(defn)
    ctx, mock = ctx_voor(def_id, url)
    adapter.search(ctx, C.SearchQuery(kind="search", q="Frieren 05"))
    ontvangen = parse_qs(mock.seen[-1].split("?", 1)[1])
    assert ontvangen[veld] == ["Frieren 05"], mock.seen


def test_zoekvormen_zijn_eerlijk_gedeclareerd() -> None:
    """MOCK-loos. EZTV zoekt alleen op IMDb-nummer (geen loze tekstvraag), SubsPlease is alleen een lijst (RSS):
    de planner slaat een tekstvraag daar over (``skipped_scope``), een id-vraag of de lijst gaat wel door."""
    def caps(def_id: str) -> C.Capabilities:
        url = parser.parse(definities.DEFINITIONS[def_id][1].encode()).links[0]
        return DefinitionAdapter(parser.parse(definities.DEFINITIONS[def_id][1].encode())).capabilities(
            ctx_voor(def_id, url)[0])

    eztv, subs, yts = caps("eztv-api"), caps("subsplease-rss"), caps("yts-api")
    assert (eztv.search_modes, eztv.id_params, eztv.text_modes, eztv.rss) == (("tvsearch",), ("imdbid",), (), True)
    assert (subs.search_modes, subs.id_params, subs.text_modes, subs.rss) == ((), (), (), True)
    assert set(yts.text_modes or ()) == {"search", "movie"} and yts.id_params == ("imdbid",)

    def ix(c: C.Capabilities) -> Indexer:
        return Indexer("direct:x", "x", "torrent", run=lambda q: [], id_params=c.id_params,
                       search_modes=c.search_modes, text_modes=c.text_modes)

    tekst = SearchRequest(kind="tvsearch", titles=("The Expanse",), season=2, episode=5)
    assert matching.query_for(tekst, ix(eztv)) is None, "EZTV krijgt geen tekstvraag"
    assert matching.query_for(tekst, ix(subs)) is None, "SubsPlease krijgt geen tekstvraag"
    query, basis = matching.query_for(SearchRequest(kind="tvsearch", titles=("The Expanse",), imdb_id="tt3230854"),
                                      ix(eztv)) or (None, "")
    assert basis == "id" and query is not None and query.imdb_id == "tt3230854" and not query.q
    defn = parser.parse(definities.EZTV.encode())
    _, params, _ = interpreter.build_request(defn, "https://eztvx.to", query, {}, "K1")
    assert params == {"limit": "50", "imdb_id": "3230854"}
    # zonder text_modes (Torznab-caps of een oudere adapter) blijft het oude gedrag: elke zoekvorm draagt tekst
    oud = Indexer("direct:o", "o", "torrent", run=lambda q: [], search_modes=("tvsearch",))
    assert matching.query_for(tekst, oud) is not None


def test_ongeldige_infohash_geeft_geen_release() -> None:
    """MOCK-loos. Een infohash moet exact 40 hex-tekens zijn: te kort (32), te lang of met niet-hex-tekens levert
    geen magnet en geen release zonder download of magnet."""
    adapter = DefinitionAdapter(parser.parse(definities.TORRENTS_CSV.encode()))

    def lees(*hashes: str) -> list[Any]:
        body = json.dumps({"torrents": [{"infohash": h, "name": f"MOCK.{i}.1080p", "size_bytes": 1, "seeders": 1}
                                        for i, h in enumerate(hashes)]}).encode()
        return adapter.parse(C.RawPage("direct:torrents-csv", body, "application/json"))

    fout = ["a" * 32, "a" * 41, "g" * 40, "z" + "a" * 39, "a" * 39 + " ", " " + "a" * 39, ""]
    for h in fout:
        with pytest.raises(EngineError) as exc:
            lees(h)
        assert exc.value.status == "blocked_by_policy", h
    goed = lees(*fout, "A" * 40)
    assert [r.infohash_v1 for r in goed] == ["a" * 40]
    assert all(r.download_url and r.download_url.startswith("magnet:?xt=urn:btih:" + "a" * 40) for r in goed)


def test_titel_kan_geen_magnetparameters_injecteren() -> None:
    """MOCK-loos. De titel gaat volledig gecodeerd (``quote(title, safe='')``) in ``dn``: ``&tr=``, ``&xs=``, ``#`` en
    ``%`` worden geen eigen parameter of fragment."""
    adapter = DefinitionAdapter(parser.parse(definities.TORRENTS_CSV.encode()))
    titel = "MOCK&tr=https://evil.example&xs=bad#frag%20"
    body = json.dumps({"torrents": [{"infohash": "b" * 40, "name": titel, "size_bytes": 1, "seeders": 1}]}).encode()
    [release] = adapter.parse(C.RawPage("direct:torrents-csv", body, "application/json"))
    magnet = release.extra["magnet"]
    assert magnet == f"magnet:?xt=urn:btih:{'b' * 40}&dn={quote(titel, safe='')}"
    assert "&tr=" not in magnet and "&xs=" not in magnet and "#" not in magnet and "evil.example&" not in magnet
    delen = urlsplit(magnet)
    assert delen.fragment == "" and parse_qs(delen.query) == {"xt": [f"urn:btih:{'b' * 40}"], "dn": [titel]}
    assert release.download_url == magnet


def test_meegeleverd_laden_is_idempotent_en_overschrijft_geen_beheerder() -> None:
    m = U.UpdateManager(U.MemoryStore(), audit=lambda *a: None)
    assert sorted(m.ensure_bundled()) == sorted(definities.DEFINITIONS)
    assert m.ensure_bundled() == []
    for def_id in definities.DEFINITIONS:
        rec = m.view(m.store.get(def_id))
        assert rec["register"] == "meegeleverd" and rec["active_version"] == 1 and rec["protocol"] == "torrent"
        assert rec["versions"][0]["provenance"]["license"] == "GPL-3.0-only"


# ------------------------------------------------------------------ 2. installeren via de API
def eigen_definitie(def_id: str = "mso-proef-eigen") -> str:
    return definities.TORRENTS_CSV.replace("id: torrents-csv", f"id: {def_id}").replace(
        "https://torrents-csv.com", "https://eigen-bron.example")


def test_installeren_via_de_api(admin: Any, operator: Any, db: Any) -> None:
    """MOCK-loos (er wordt niets opgehaald). Geldig → actief; vijandig, challenge of script → 422."""
    url = "/api/v1/definitions/install"
    assert operator.post(url, json={"content": eigen_definitie()}).status_code == 403
    r = admin.post(url, json={"content": eigen_definitie()})
    assert r.status_code == 200, r.text
    uit = r.json()
    assert {k: uit[k] for k in ("id", "version", "state", "protocol", "label")} == {
        "id": "mso-proef-eigen", "version": 1, "state": "actief", "protocol": "torrent", "label": "Torrents-CSV"}
    assert len(uit["sha256"]) == 64 and uit["links"] == ["https://eigen-bron.example"]
    assert admin.post(url, json={"content": eigen_definitie()}).json()["version"] == 1, "zelfde inhoud: zelfde versie"
    item = next(i for i in admin.get("/api/v1/definitions").json()["items"] if i["id"] == "mso-proef-eigen")
    assert item["active_version"] == 1 and item["login_method"] is None and item["protocol"] == "torrent"

    for vector in ("def_challenge.yaml", "def_script.yaml", "def_vreemde_host.yaml", "def_intern_adres.yaml"):
        r = admin.post(url, json={"content": (VECTOREN / vector).read_text(encoding="utf-8")})
        assert r.status_code == 422, (vector, r.text)
    assert admin.post(url, json={"content": eigen_definitie(), "register": "meegeleverd"}).status_code == 422
    U.ensure_bundled()
    overname = definities.NYAA.replace("https://nyaa.si", "https://kaping.example")
    assert admin.post(url, json={"content": overname}).status_code == 409, "een meegeleverde id blijft van haar"


def test_installeren_verdachte_hostwijziging_gaat_in_quarantaine(admin: Any, db: Any) -> None:
    """MOCK-loos. Een nieuwe versie met een andere host komt via ``install`` in quarantaine; versie 1 blijft actief."""
    url = "/api/v1/definitions/install"
    assert admin.post(url, json={"content": eigen_definitie()}).json()["state"] == "actief"
    andere_host = eigen_definitie().replace("https://eigen-bron.example", "https://andere-bron.example")
    r = admin.post(url, json={"content": andere_host})
    assert r.status_code == 200 and (r.json()["version"], r.json()["state"]) == (2, "quarantaine"), r.text
    item = next(i for i in admin.get("/api/v1/definitions").json()["items"] if i["id"] == "mso-proef-eigen")
    assert item["active_version"] == 1 and item["links"] == ["https://eigen-bron.example"]
    assert {v["version"]: v["state"] for v in item["versions"]} == {1: "actief", 2: "quarantaine"}
    assert "verdachte_wijziging: links" in next(v["reason"] for v in item["versions"] if v["version"] == 2)


def test_installeren_weigert_extern_register_en_stil_heractiveren(admin: Any, db: Any) -> None:
    """MOCK-loos. Een register op afstand is niet handmatig aan te vullen (422); exact een versie die op ``vorige``
    staat opnieuw installeren met ``activate`` geeft 409 in plaats van 200 zonder effect."""
    url = "/api/v1/definitions/install"
    meta = U.MANAGER.store.meta()
    meta["registers"]["extern"] = {"url": "https://register.example/index.json", "pin": ""}
    U.MANAGER.store.set_meta(meta)
    r = admin.post(url, json={"content": eigen_definitie("mso-proef-extern"), "register": "extern"})
    assert r.status_code == 422 and "van afstand" in r.json()["detail"], r.text
    assert U.MANAGER.store.get("mso-proef-extern") is None and "serial" not in U.MANAGER.registers()["extern"]

    v1 = eigen_definitie()
    assert admin.post(url, json={"content": v1}).json()["state"] == "actief"
    r = admin.post(url, json={"content": v1.replace("size: 50", "size: 40")})
    assert r.status_code == 200 and (r.json()["version"], r.json()["state"]) == (2, "actief"), r.text
    r = admin.post(url, json={"content": v1})
    assert r.status_code == 409 and "bestaat al met status vorige" in r.json()["detail"], r.text
    item = next(i for i in admin.get("/api/v1/definitions").json()["items"] if i["id"] == "mso-proef-eigen")
    assert item["active_version"] == 2, "niets gewijzigd"
    r = admin.post(url, json={"content": v1, "activate": False})
    assert r.status_code == 200 and (r.json()["version"], r.json()["state"]) == (1, "vorige"), "alleen tonen mag"


def test_installeren_keurt_compat_en_kent_een_limiet(admin: Any, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """MOCK-loos. ``install`` roept de compatibiliteitsproef aan (weigering → 422, niets opgeslagen) en staat hooguit
    20 installaties per minuut per beheerder toe (daarna 429)."""
    url = "/api/v1/definitions/install"

    def weiger(defn: Any, **kw: Any) -> None:
        raise EngineError("definition_limit", "MOCK: compat weigert")

    monkeypatch.setattr(U, "compat", weiger)
    r = admin.post(url, json={"content": eigen_definitie("mso-proef-compat")})
    assert r.status_code == 422 and r.json()["detail"] == {"reason": "compatibiliteit", "message": "definition_limit"}
    assert U.MANAGER.store.get("mso-proef-compat") is None
    monkeypatch.undo()

    limiter.reset()
    for _ in range(20):
        assert admin.post(url, json={"content": eigen_definitie()}).status_code == 200
    r = admin.post(url, json={"content": eigen_definitie()})
    assert r.status_code == 429 and "Te veel installaties" in r.json()["detail"], r.text
    limiter.reset()


# ------------------------------------------------------------------ 3. ontdekking: zes open torrentbronnen
def ontdek(db: Any) -> list[dict[str, Any]]:
    """Drie rondes (MOCK-proef via de eigen engine): ontdekt → proef → actief, zonder Prowlarr."""
    db.execute("UPDATE connectors SET enabled=true, url='http://localhost' WHERE id='qbittorrent'")
    sr.put({"discovery.trial_min_ok": 1}, "test")
    hooks = workflow.Hooks(probe=lambda e: proef_via_engine(registry.get_row(e["direct_slug"])))
    rondes = [workflow.run("torrentproef", hooks), workflow.run("torrentproef", hooks)]
    db.execute("UPDATE discovery_state SET trial_until = now() - interval '1 day' WHERE lifecycle = 'proef'")
    rondes.append(workflow.run("torrentproef", hooks))
    return rondes


ECHT = {e["id"]: e for e in bundled.OPEN_TORRENTS}


def test_ontdekking_activeert_de_zes_open_torrentbronnen(db: Any, manage_mode: None, bron: Bronnen) -> None:
    """MOCK. De ronde laadt zelf de meegeleverde definities; Torznab (AnimeTosho) en de definitiebronnen worden
    aangemaakt, beproefd en actief. Geen voorbeeldadres wordt bevraagd, Prowlarr niet."""
    rondes = ontdek(db)
    assert all(r["steps"].get("fouten", 0) == 0 for r in rondes), rondes
    rijen = {r["slug"]: r for r in registry.list_rows()}
    assert set(rijen) == set(ECHT) and all(r["enabled"] for r in rijen.values()), rijen
    for slug, e in ECHT.items():
        rij = registry.get_row(slug)
        assert (rij["kind"], registry.adapter_of(rij)) == ("torznab", e["adapter"]), slug
        assert registry.public_view(rij).get("definition_id") == e.get("definition_id"), slug
    assert {h.split("/", 1)[0] for h in bron.seen} == {*MOCK_BRONNEN, ANIMETOSHO} - {"feed.rss-proef.example"}
    assert not any(".example" in s for s in bron.seen)


# ------------------------------------------------------------------ 4. zoeken, RSS en de Torznab-feed
def rss_indexer() -> None:
    registry.save({"kind": "torznab", "adapter": "rss", "label": "Eigen feed", "url": "https://feed.rss-proef.example/rss",
                   "enabled": True, "access_class": "K1", "scopes": ["normal"]}, slug="rss-proef")


def test_zoeken_en_torznab_feed_met_alleen_native_torrentbronnen(admin: Any, client: Any, db: Any,
                                                                 manage_mode: None, bron: Bronnen) -> None:
    """MOCK. Tekstzoeken, de RSS-lijst (vraag zonder term) en ``/torznab/api`` over alleen native torrentbronnen;
    een RSS-feed doet niet mee aan een tekstvraag (``skipped_scope``) maar wel aan de lijst."""
    ontdek(db)
    rss_indexer()
    klaar = readiness.endpoint_sources("torznab")
    assert klaar["ready"] and all(s["rss"] for s in klaar["sources"]), klaar

    res = search(admin, q="Frieren", category="tv-anime")
    uitslag = bronnen(res)
    assert res["items"] and uitslag["direct:nyaa-si"] == "ok", uitslag
    assert uitslag["direct:subsplease"] == "skipped_scope", "SubsPlease is alleen een lijst: geen loze tekstvraag"
    assert all(i["protocol"] == "torrent" for i in res["items"])
    res = search(admin, q="The Expanse", category="tv")  # gewoon bereik: de anime-bronnen doen niet mee
    uitslag = bronnen(res)
    assert uitslag["direct:nyaa-si"] == "skipped_scope", uitslag
    assert uitslag["direct:eztv"] == "skipped_scope", "EZTV zoekt alleen op IMDb-nummer"
    assert uitslag["direct:rss-proef"] == "skipped_scope", "een RSS-feed zoekt niet op tekst"
    voor = len(bron.seen)
    res = search(admin, q="The Expanse", imdb="tt3230854", category="tv")
    assert bronnen(res)["direct:eztv"] == "ok" and "The Expanse S02E05 1080p WEB h264-MOCK" in titels_uit(res)
    assert any(s.startswith("eztvx.to/api/get-torrents?") and "imdb_id=3230854" in s for s in bron.seen[voor:])

    key = feed_sleutel(admin)
    lijst = titels(client.get("/torznab/api", params={"t": "search", "apikey": key}))
    assert "MOCK.The.Expanse.S02E05.720p-RSS" in lijst, "de RSS-feed doet mee aan de lijst"
    assert any("Frieren" in t for t in lijst) and "Dune: Part Two (2024)" in lijst, "definities ook (RSS)"
    zoek = titels(client.get("/torznab/api", params={"t": "search", "q": "Frieren", "apikey": key}))
    assert zoek and any("Frieren" in t for t in zoek)
    film = titels(client.get("/torznab/api", params={"t": "movie", "q": "Dune", "apikey": key}))
    assert any("Dune" in t for t in film)


def titels_uit(res: dict[str, Any]) -> list[str]:
    return [i["title"] for i in res["items"]]


def test_readiness_rss_volgt_de_veldtoewijzing(db: Any) -> None:
    """Zonder verkeer. Een veldtoewijzing telt alleen mee voor de RSS-lijst als zij dat zelf zegt."""
    basis = {"kind": "torznab", "url": "https://json-bron.example", "enabled": True, "access_class": "K1"}
    kaart = {"items": "data.*", "fields": {"title": "name", "download": "link"}}
    registry.save({**basis, "label": "Zonder rss", "adapter": "http_json", "mapping": kaart}, slug="json-zonder")
    registry.save({**basis, "label": "Met rss", "adapter": "http_json", "mapping": {**kaart, "rss": True}},
                  slug="json-met")
    per_bron = {s["source_id"]: s["rss"] for s in readiness.endpoint_sources("torznab")["sources"]}
    assert per_bron["direct:json-zonder"] is False and per_bron["direct:json-met"] is True
    assert registry.public_view(registry.get_row("json-met"))["mapping"]["rss"] is True


# ------------------------------------------------------------------ 5. Prowlarr-migratie
def test_migratie_herkent_open_torrentbronnen_uit_de_catalogus(admin: Any, db: Any, manage_mode: None,
                                                               prowlarr: MockProwlarr) -> None:  # noqa: F811
    """MOCK-Prowlarr. Cardigann-indexers met een eigen tegenhanger in de catalogus (nyaasi, eztv, yts,
    animetosho) worden overgezet naar de native definitie of Torznab, zonder iets uit Prowlarr over te nemen."""
    bundel()
    prowlarr.indexers += [
        {"id": 6, "name": "EZTV", "implementation": "Cardigann", "definitionName": "eztv", "protocol": "torrent",
         "privacy": "public", "enable": True, "priority": 25, "tags": [], "indexerUrls": ["https://eztv.re"],
         "fields": []},
        {"id": 7, "name": "YTS", "implementation": "Cardigann", "definitionName": "yts", "protocol": "torrent",
         "privacy": "public", "enable": True, "priority": 25, "tags": [], "indexerUrls": ["https://yts.mx"],
         "fields": [f("torrentBaseSettings.minimumSeeders", 1)]},
        {"id": 8, "name": "AnimeTosho", "implementation": "Cardigann", "definitionName": "animetosho",
         "protocol": "torrent", "privacy": "public", "enable": True, "priority": 25, "tags": [1],
         "indexerUrls": ["https://animetosho.org"], "fields": []},
        {"id": 9, "name": "TorrentsCSV", "implementation": "Cardigann", "definitionName": "torrentscsv",
         "protocol": "torrent", "privacy": "public", "enable": True, "priority": 25, "tags": [],
         "indexerUrls": ["https://torrents-csv.com"], "fields": []},
        {"id": 10, "name": "SubsPlease", "implementation": "Cardigann", "definitionName": "subsplease",
         "protocol": "torrent", "privacy": "public", "enable": True, "priority": 25, "tags": [1],
         "indexerUrls": ["https://subsplease.org"], "fields": []},
    ]
    run = begin(admin)
    tot(admin, run, 5)
    over = {p["name"]: p for p in admin.get(f"{MIGRATIE}/{run}/preview").json()["overdraagbaar"]}
    assert {"Nyaa", "EZTV", "YTS", "AnimeTosho", "TorrentsCSV", "SubsPlease"} <= set(over), over
    assert (over["Nyaa"]["adapter"], over["Nyaa"]["definition_id"], over["Nyaa"]["url"]) == (
        "definition", "nyaa-si", "https://nyaa.si")
    assert (over["AnimeTosho"]["adapter"], over["AnimeTosho"]["kind"]) == ("torznab", "torznab")
    for naam, def_id in (("Nyaa", "nyaa-si"), ("EZTV", "eztv-api"), ("YTS", "yts-api"),
                         ("TorrentsCSV", "torrents-csv"), ("SubsPlease", "subsplease-rss")):
        rij = registry.get_row(over[naam]["slug"])
        assert rij is not None and registry.adapter_of(rij) == "definition" and rij["kind"] == "torznab", naam
        assert registry.public_view(rij).get("definition_id") == def_id, naam
    assert registry.get_row(over["AnimeTosho"]["slug"])["url"] == "https://feed.animetosho.org"


# ------------------------------------------------------------------ 6. de knop 'Testen' vóór opslaan
def test_testknop_voor_definitie_en_rss(admin: Any, db: Any, bron: Bronnen) -> None:
    """MOCK. ``POST /api/v1/indexers/direct/test`` met de inrichting van de engine, zonder iets op te slaan."""
    U.ensure_bundled()
    url = "/api/v1/indexers/direct/test"
    r = admin.post(url, json={"kind": "torznab", "url": "https://nyaa.si", "adapter": "definition",
                              "definition_id": "nyaa-si", "access_class": "K1"})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    r = admin.post(url, json={"kind": "torznab", "url": "https://feed.rss-proef.example/rss", "adapter": "rss",
                              "access_class": "K1"})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    fout = admin.post(url, json={"kind": "torznab", "url": "https://nyaa.si", "adapter": "definition",
                                 "definition_id": "bestaat-niet", "access_class": "K1"})
    assert fout.status_code == 422, fout.text
    assert registry.list_rows() == [], "de testknop slaat niets op"


# ------------------------------------------------------------------ 7. procesgrens en downloader
def test_api_opstart_laadt_de_meegeleverde_definities(admin: Any, db: Any) -> None:
    """De losse API (compose, of vóór de werker) laadt de meegeleverde definities zelf bij het opstarten."""
    from mso.app import init_runtime

    assert admin.get("/api/v1/definitions").json()["count"] == 0
    init_runtime(db, migrate=False)
    items = {i["id"]: i for i in admin.get("/api/v1/definitions").json()["items"]}
    assert set(items) == set(definities.DEFINITIONS)
    assert all(i["active_version"] == 1 and i["register"] == "meegeleverd" for i in items.values())
    init_runtime(db, migrate=False)  # tweede proces of herstart: niets dubbel
    assert admin.get("/api/v1/definitions").json()["count"] == len(definities.DEFINITIONS)


def test_activeren_vraagt_een_gekoppelde_qbittorrent(admin: Any, db: Any, manage_mode: None, bron: Bronnen) -> None:
    """Zonder qBittorrent maakt ook een keuze van een beheerder geen torrentindexer aan (stap 5); daarna wel."""
    workflow.run("torrentproef")
    url = "/api/v1/discovery/entries/nyaa-si"
    assert admin.post(f"{url}/choose").status_code == 200
    r = admin.post(f"{url}/activate")
    assert r.status_code == 409 and "geen downloader voor torrent" in r.json()["detail"], r.text
    assert registry.list_rows() == []
    db.execute("UPDATE connectors SET enabled=true, url='http://localhost' WHERE id='qbittorrent'")
    r = admin.post(f"{url}/activate")
    assert r.status_code == 200, r.text
    rij = registry.get_row("nyaa-si")
    assert rij["enabled"] and registry.adapter_of(rij) == "definition"


def test_activeren_overschrijft_nooit_een_eigen_indexer_en_lekt_geen_sleutel(admin: Any, db: Any, manage_mode: None,
                                                                              bron: Bronnen) -> None:
    """MOCK. Reproductie van de review: een ronde zonder qBittorrent, daarna maakt de beheerder zelf een K7-indexer
    ``animetosho`` met eigen adres en geheime sleutel. Kiezen of activeren van de catalogusregel ``animetosho`` geeft
    409 en laat die rij en sleutel ongemoeid; de sleutel gaat nooit naar ``feed.animetosho.org``."""
    workflow.run("torrentproef")  # zonder qBittorrent: niets aangemaakt, de regel is niet als dubbel gemarkeerd
    assert catalog.entry("animetosho", db)["duplicate_of"] is None
    registry.save({"kind": "torznab", "label": "Eigen proxy", "url": "https://proxy.eigen.example", "enabled": True,
                   "access_class": "K7", "scopes": ["anime"]}, slug="animetosho", api_key="GEHEIM-SLEUTEL-123")
    voor = registry.get_row("animetosho")
    db.execute("UPDATE connectors SET enabled=true, url='http://localhost' WHERE id='qbittorrent'")

    for actie in ("activate", "choose"):
        r = admin.post(f"/api/v1/discovery/entries/animetosho/{actie}")
        assert r.status_code == 409 and "direct:animetosho" in r.json()["detail"], (actie, r.text)
        assert registry.get_row("animetosho") == voor, actie
    assert get_vault().get(registry.vault_name("animetosho")) == "GEHEIM-SLEUTEL-123"
    e = catalog.entry("animetosho", db)
    assert (e["direct_slug"], e["approved"]) == (None, False), "een geweigerde keuze legt ook niets vast"

    hooks = workflow.Hooks(probe=lambda e: proef_via_engine(registry.get_row(e["direct_slug"])))
    workflow.run("torrentproef", hooks)  # de ronde ziet de eigen indexer als dubbel en raakt haar niet
    assert registry.get_row("animetosho")["url"] == "https://proxy.eigen.example"
    assert catalog.entry("animetosho", db)["duplicate_of"] == "direct:animetosho"
    assert not any(s.startswith(ANIMETOSHO) for s in bron.seen), bron.seen
    assert not any("GEHEIM" in s for s in bron.seen if not s.startswith("proxy.eigen.example"))
    with pytest.raises(ValueError, match="eigen indexer met deze slug"):  # ook _create zelf overschrijft nooit
        workflow._create(catalog.entry("animetosho", db))
    assert registry.get_row("animetosho") == voor


def eigen_k7_animetosho() -> dict[str, Any]:
    """De beheerder maakt zelf een K7-indexer ``animetosho`` met eigen adres en geheime sleutel."""
    registry.save({"kind": "torznab", "label": "Eigen proxy", "url": "https://proxy.eigen.example", "enabled": True,
                   "access_class": "K7", "scopes": ["anime"]}, slug="animetosho", api_key="GEHEIM-SLEUTEL-123")
    return registry.get_row("animetosho")  # type: ignore[return-value]


def eigen_rij_ongemoeid(voor: dict[str, Any]) -> None:
    rij = registry.get_row("animetosho")
    assert rij == voor and (rij["url"], rij["access_class"]) == ("https://proxy.eigen.example", "K7"), rij
    assert get_vault().get(registry.vault_name("animetosho")) == "GEHEIM-SLEUTEL-123"


@pytest.mark.parametrize("verouderd", [False, True], ids=["opgeschoond", "kunstmatig-verouderd"])
def test_verwijderen_en_heraanmaken_met_dezelfde_slug_raakt_de_eigen_indexer_niet(
        admin: Any, db: Any, manage_mode: None, bron: Bronnen, verouderd: bool) -> None:
    """MOCK. Scenario uit de herreview: de catalogusregel ``animetosho`` krijgt ``direct_slug=animetosho``, de
    indexer wordt verwijderd (``direct_slug`` wordt leeg; ook een kunstmatig verouderde ``direct_slug`` wordt
    afgevangen), daarna maakt de beheerder een eigen K7-indexer met dezelfde slug. Een nieuwe ronde laat adres,
    klasse en sleutel ongemoeid en stuurt de sleutel nooit naar ``feed.animetosho.org``."""
    ontdek(db)
    assert catalog.entry("animetosho", db)["direct_slug"] == "animetosho"
    assert admin.delete("/api/v1/indexers/direct/animetosho").status_code == 200
    assert registry.get_row("animetosho") is None
    assert catalog.entry("animetosho", db)["direct_slug"] is None, "verwijderen laat geen verouderde slug achter"
    if verouderd:
        db.execute("UPDATE discovery_state SET direct_slug='animetosho' WHERE catalog_id='animetosho'")
    voor = eigen_k7_animetosho()
    bron.seen.clear()

    hooks = workflow.Hooks(probe=lambda e: proef_via_engine(registry.get_row(e["direct_slug"])))
    for _ in range(2):
        workflow.run("torrentproef", hooks)
        eigen_rij_ongemoeid(voor)
    e = catalog.entry("animetosho", db)
    assert (e["lifecycle"], e["duplicate_of"], e["direct_slug"]) == ("ontdekt", "direct:animetosho", None), e
    assert not any(s.startswith(ANIMETOSHO) for s in bron.seen), bron.seen
    assert not any("GEHEIM" in s for s in bron.seen if not s.startswith("proxy.eigen.example"))
    r = admin.post("/api/v1/discovery/entries/animetosho/activate")
    assert r.status_code == 409 and "direct:animetosho" in r.json()["detail"], r.text
    eigen_rij_ongemoeid(voor)


def test_sleutel_bij_de_catalogusregel_vervangt_nooit_die_van_een_eigen_indexer(admin: Any, db: Any,
                                                                                 manage_mode: None) -> None:
    """``set_secret`` op ``animetosho`` terwijl een eigen K7-indexer met dezelfde slug bestaat: 409, ook als de
    regel een (verouderde) ``direct_slug`` heeft; de kluissleutel blijft ``GEHEIM-SLEUTEL-123``."""
    workflow.run("torrentproef")
    voor = eigen_k7_animetosho()
    for slug in (None, "animetosho"):
        db.execute("UPDATE discovery_state SET direct_slug=%s WHERE catalog_id='animetosho'", (slug,))
        r = admin.post("/api/v1/discovery/entries/animetosho/secret", json={"value": "ANDERE-SLEUTEL"})
        assert r.status_code == 409 and "diens sleutel wordt niet overschreven" in r.json()["detail"], r.text
        eigen_rij_ongemoeid(voor)
