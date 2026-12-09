"""Protocoladapters (spoor S2) tegen de simulators uit ``msomocks``: Newznab, Torznab, Spotweb, RSS, JSON, XML,
HTML, authenticatie, categorietoewijzing en het register."""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from msomocks import newznab as nz
from msomocks import spotweb as spot

from mso.features.indexer_engine import adapters as A
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine import health
from mso.features.indexer_engine.adapters import common, html
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.ratelimit import IndexerLimiter, RateSpec

BASE = "https://indexer.example"
KEY = "nz-test-key"
RUIM = RateSpec(per_minute=1000, per_host=8)


def resolver(host: str, port: int) -> list[str]:
    """Namen wijzen naar een publiek adres; een letterlijk adres blijft wat het is (zodat intern intern blijft)."""
    try:
        return [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        return ["93.184.216.34"]


def via(app: Any) -> httpx.MockTransport:
    """Stuurt elk verzoek van de ophaallaag door naar een ASGI-simulator, ongeacht de host."""
    client = TestClient(app, base_url=BASE, follow_redirects=False)

    def handle(request: httpx.Request) -> httpx.Response:
        sent = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "accept-encoding")}
        r = client.get(request.url.raw_path.decode(), headers=sent)
        keep = {k: v for k, v in r.headers.items() if k.lower() not in ("content-length", "content-encoding")}
        return httpx.Response(r.status_code, headers=keep, content=iter([r.content]))

    return httpx.MockTransport(handle)


def make_ctx(transport: Any, *, options: dict[str, Any] | None = None, secrets: dict[str, str] | None = None,
             access_class: str = "K2", slug: str = "demo", url: str = BASE, limiter: IndexerLimiter | None = None,
             breakers: Breakers | None = None) -> tuple[C.AdapterContext, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    if not isinstance(transport, httpx.BaseTransport):
        handler = transport

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        transport = httpx.MockTransport(handle)
    known = {f"indexer.{slug}.{k}": v for k, v in ({"api_key": KEY} if secrets is None else secrets).items()}
    ctx = C.AdapterContext(
        f"direct:{slug}", C.IndexerConfig(slug, url, options or {}), access_class=access_class, limits=RUIM,
        limiter=limiter or IndexerLimiter(), breakers=breakers or Breakers(), secret_source=known.get,
        fetch_options={"transport": transport, "resolver": resolver})
    return ctx, requests


def reply(body: bytes | str, status: int = 200, content_type: str = "application/xml",
          headers: dict[str, str] | None = None) -> httpx.Response:
    data = body.encode() if isinstance(body, str) else body
    return httpx.Response(status, headers={"content-type": content_type, **(headers or {})}, content=iter([data]))


def raw(body: bytes | str, content_type: str = "application/xml") -> C.RawPage:
    return C.RawPage("direct:demo", body.encode() if isinstance(body, str) else body, content_type)


def status_of(call: Any) -> str:
    with pytest.raises(EngineError) as caught:
        call()
    assert KEY not in str(caught.value)
    return caught.value.status


# ------------------------------------------------------------------ register
def test_register_kent_elke_adapter_en_weigert_een_onbekende() -> None:
    assert set(A.REGISTRY) == {"newznab", "torznab", "spotweb", "rss", "http_json", "http_xml", "html"}
    for name, cls in A.REGISTRY.items():
        assert issubclass(cls, C.Adapter) and cls.name == name
        cls()  # zonder argumenten bruikbaar (gezondheidscontrole van S1), met de strengste klasse
    assert A.get_adapter("torznab", access_class="K1", private=True).private is True
    with pytest.raises(ValueError):
        A.get_adapter("bestaat-niet")
    with pytest.raises(ValueError):
        A.get_adapter("newznab", access_class="K9")


def test_aanmelden_in_het_gedeelde_register_is_een_bewuste_stap(monkeypatch: pytest.MonkeyPatch) -> None:
    assert set(A.REGISTRY) | {"definition"} <= set(C.ADAPTERS)  # golf 2: aangemeld bij het laden van het pakket
    monkeypatch.setattr(C, "ADAPTERS", {})
    monkeypatch.setattr(A, "ADAPTERS", C.ADAPTERS)
    monkeypatch.setattr(health, "ADAPTERS", C.ADAPTERS)
    assert A.register_all() == A.REGISTRY and A.register_all() == A.REGISTRY  # herhaalbaar
    ctx, requests = make_ctx(via(nz.create_app()))
    assert health.check(C.ADAPTERS["newznab"](), ctx).status == "ok" and requests == []
    kapot, _ = make_ctx(via(nz.create_app(auth="fail")))
    result = health.check(C.ADAPTERS["newznab"](), kapot)
    assert result.status == "ok"  # caps vraagt bij deze simulator geen sleutel
    dicht, _ = make_ctx(via(nz.create_app(error500=1)))
    assert health.check(C.ADAPTERS["torznab"](), dicht).status == "unavailable"


def test_geen_adapter_roept_een_eigen_xml_parser_aan() -> None:
    # T §4.4: XML komt alleen binnen via de ene ingang van de ophaallaag
    for path in Path(common.__file__).parent.glob("*.py"):
        source = path.read_text()
        for verboden in ("defusedxml", "xml.etree", "xml.dom", "xml.sax", "lxml", "expat", "eval(", "exec(",
                         "subprocess", "import httpx", "import requests", "urllib.request", "socket"):
            assert verboden not in source, f"{path.name} gebruikt {verboden}"


# ------------------------------------------------------------------ Newznab
def test_newznab_caps_search_tvsearch_movie_en_rss() -> None:
    app = nz.create_app()
    ctx, _ = make_ctx(via(app))
    adapter = A.get_adapter("newznab", access_class="K2")
    caps = adapter.capabilities(ctx)
    assert caps.search_modes == ("search", "tvsearch", "movie") and caps.rss
    assert caps.id_params == ("tvdbid", "imdbid", "tmdbid") and 5070 in caps.categories and 2040 in caps.categories
    assert (caps.limit_default, caps.limit_max) == (50, 100)
    assert adapter.health(ctx).status == "ok"

    found = adapter.parse(adapter.search(ctx, C.SearchQuery(q="Dune")))
    assert {r.title for r in found} == {f["title"] for f in nz.FIXTURES if "Dune" in f["title"]}
    r = found[0]
    assert isinstance(r, C.EngineRelease) and (r.adapter, r.access_class, r.download_kind) == ("newznab", "K2", "nzb")
    assert r.protocol == "usenet" and r.origin == "direct" and r.imdb_id == "tt15239678" and r.tmdb_id == 693134
    assert r.size_bytes and r.publish_date and r.grabs is not None and r.parsed.resolution in (1080, 2160)
    assert 2000 in r.categories and r.native_categories and r.seeders is None and r.private is None
    assert KEY not in (r.download_url or "") and "apikey" not in (r.download_url or "")  # T §4.8

    tv = adapter.parse(adapter.search(ctx, C.SearchQuery("tvsearch", tvdb_id=280619, season=2, episode=5,
                                                         imdb_id="tt3230854", categories=(5000, 5040))))
    assert tv and all("S02E05" in r.title for r in tv)
    assert app.state.calls[-1]["params"] | {"limit": "", "offset": ""} == {
        "t": "tvsearch", "extended": "1", "season": "2", "ep": "5", "tvdbid": "280619", "imdbid": "3230854",
        "cat": "5000,5040", "limit": "", "offset": ""}
    movie = adapter.parse(adapter.search(ctx, C.SearchQuery("movie", imdb_id="tt15239678", tmdb_id=693134)))
    assert len(movie) == 2 and app.state.calls[-1]["params"]["tmdbid"] == "693134"
    feed = adapter.parse(adapter.rss(ctx, [5070], 10))
    assert feed and all(5070 in r.categories for r in feed) and "q" not in app.state.calls[-1]["params"]
    assert all(c["trace"] is None for c in app.state.calls)  # geen kringkop naar een vreemde indexer


def test_newznab_paginering_vraagt_per_pagina_en_stopt() -> None:
    app = nz.create_app()
    ctx, _ = make_ctx(via(app))
    adapter = A.get_adapter("newznab")
    query: C.SearchQuery | None = C.SearchQuery(limit=3)
    titles: list[str] = []
    offsets: list[int] = []
    while query is not None:
        offsets.append(query.offset)
        page = adapter.search(ctx, query)
        titles += [r.title for r in adapter.parse(page)]
        query = adapter.next_page(query, page)
    assert offsets == [0, 3, 6] and sorted(titles) == sorted(f["title"] for f in nz.FIXTURES)
    assert adapter.next_page(C.SearchQuery(), raw("<rss><channel></channel></rss>")) is None


def test_newznab_nzb_resolutie_met_sleutel_alleen_naar_de_eigen_host() -> None:
    app = nz.create_app()
    ctx, _ = make_ctx(via(app))
    adapter = A.get_adapter("newznab")
    release = adapter.parse(adapter.search(ctx, C.SearchQuery(q="Dune")))[0]
    fetched = adapter.resolve_download(ctx, release)
    assert fetched.kind == "nzb" and fetched.body.startswith(b"<?xml") and b"<nzb" in fetched.body

    seen: list[httpx.Request] = []

    def elders(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply(nz.nzb_bytes("x", "Mock"), content_type="application/x-nzb")

    ctx2, _ = make_ctx(elders, options={"auth": "header"}, secrets={"header": KEY})
    release.download_url = "https://elders.example/get/1.nzb"
    assert adapter.resolve_download(ctx2, release).kind == "nzb"
    assert seen and KEY not in str(seen[0].url) and KEY not in str(dict(seen[0].headers))


@pytest.mark.parametrize(("faults", "verwacht"), [
    ({"auth": "fail"}, "auth_error"), ({"ratelimit": 1}, "rate_limited"), ({"category_error": 1}, "category_error"),
    ({"error500": 1}, "unavailable"), ({"malformed": 1}, "parse_error"),
])
def test_newznab_fouten_zijn_een_klasse_en_nooit_een_leeg_resultaat(faults: dict[str, Any], verwacht: str) -> None:
    ctx, _ = make_ctx(via(nz.create_app(**faults)))
    adapter = A.get_adapter("newznab")
    query = C.SearchQuery(q="Dune", categories=(2000,))
    assert status_of(lambda: adapter.parse(adapter.search(ctx, query))) == verwacht
    assert KEY not in json.dumps(ctx.breakers.snapshot())


def test_newznab_leeg_en_ontbrekende_sleutel() -> None:
    adapter = A.get_adapter("newznab")
    ctx, _ = make_ctx(via(nz.create_app(empty=1)))
    assert adapter.parse(adapter.search(ctx, C.SearchQuery(q="Dune"))) == []
    ctx, requests = make_ctx(lambda request: reply("<rss/>"), secrets={})
    assert status_of(lambda: adapter.search(ctx, C.SearchQuery(q="Dune"))) == "auth_error" and requests == []
    assert status_of(lambda: adapter.parse(raw('<error code="501" description="Daily download limit"/>'))) \
        == "quota_exhausted"
    assert status_of(lambda: adapter.parse(raw("<html/>"))) == "parse_error"


# ------------------------------------------------------------------ Torznab
def test_torznab_seeders_leechers_magnet_en_torrentresolutie() -> None:
    app = nz.create_app(protocol="torrent", private=True)
    ctx, _ = make_ctx(via(app))
    adapter = A.get_adapter("torznab", access_class="K2", private=True)
    assert adapter.capabilities(ctx).search_modes == ("search", "tvsearch", "movie")
    r = adapter.parse(adapter.search(ctx, C.SearchQuery(q="Frieren")))[0]
    assert (r.protocol, r.seeders, r.leechers, r.private, r.freeleech) == ("torrent", 25, 5, True, False)
    assert r.infohash_v1 == nz.infohash(r.title, True) and r.extra["magnet"].startswith("magnet:?xt=urn:btih:")
    assert r.download_kind == "torrent" and r.extra["upload_volume_factor"] == "1" and 5070 in r.categories
    fetched = adapter.resolve_download(ctx, r)
    assert fetched.kind == "torrent" and fetched.body.startswith(b"d8:announce")

    r.download_url = None  # alleen een magnet: geen verzoek nodig
    magnet = adapter.resolve_download(ctx, r)
    assert magnet.kind == "magnet" and magnet.magnet == r.extra["magnet"] and magnet.body == b""
    r.infohash_v1 = "a" * 40
    assert status_of(lambda: adapter.resolve_download(ctx, r)) == "parse_error"
    r.extra.pop("magnet")
    assert status_of(lambda: adapter.resolve_download(ctx, r)) == "blocked_by_policy"


def test_torznab_freeleech_ratio_en_soort_tracker_uit_de_feed() -> None:
    ns = 'xmlns:torznab="http://torznab.com/schemas/2015/feed"'
    item = ("<item><title>Mock.Show.S01E01.1080p.WEB-DL-MOCK</title><guid>g1</guid><type>{soort}</type>"
            "<link>https://indexer.example/dl/1.torrent</link><size>1000</size>"
            '<torznab:attr name="seeders" value="12"/><torznab:attr name="leechers" value="3"/>'
            '<torznab:attr name="peers" value="99"/><torznab:attr name="downloadvolumefactor" value="0"/>'
            '<torznab:attr name="uploadvolumefactor" value="2"/><torznab:attr name="minimumratio" value="1.5"/>'
            '<torznab:attr name="minimumseedtime" value="86400"/><torznab:attr name="category" value="5040"/>'
            '<torznab:attr name="category" value="100123"/></item>')
    feed = f"<rss {ns}><channel>{item}</channel></rss>"
    adapter = A.get_adapter("torznab")
    prive = adapter.parse(raw(feed.format(soort="private")))[0]
    assert (prive.seeders, prive.leechers, prive.private, prive.freeleech) == (12, 3, True, True)
    assert prive.extra["minimum_ratio"] == "1.5" and prive.extra["minimum_seed_time_s"] == "86400"
    assert prive.categories == [5040, 8000] and adapter.unmapped == {"100123": 1}  # onbekend → 8000, geteld
    publiek = adapter.parse(raw(feed.format(soort="public")))[0]
    assert publiek.private is False and publiek.freeleech is None  # factor 0 op een publieke tracker zegt niets


def test_torrent_die_iets_anders_is_dan_aangekondigd_wordt_geweigerd() -> None:
    adapter = A.get_adapter("torznab")
    ctx, _ = make_ctx(lambda request: reply(nz.torrent_bytes("x", "Andere.Film.2024.1080p-MOCK"),
                                            content_type="application/x-bittorrent"))
    release = C.EngineRelease(protocol="torrent", source_id="direct:demo", origin="direct", guid="g",
                              title="Mock.Film.2024.1080p.WEB-DL-MOCK", download_url=f"{BASE}/dl/1",
                              infohash_v1=nz.infohash("Mock.Film.2024.1080p.WEB-DL-MOCK"))
    assert status_of(lambda: adapter.resolve_download(ctx, release)) == "blocked_by_policy"
    release.infohash_v1 = nz.infohash("Andere.Film.2024.1080p-MOCK")
    assert adapter.resolve_download(ctx, release).kind == "torrent"


# ------------------------------------------------------------------ Spotweb
def test_spotweb_api_categorieen_en_eigen_foutbeelden() -> None:
    app = spot.create_app()
    ctx, _ = make_ctx(via(app), secrets={"api_key": "spot-test-key"})
    adapter = A.get_adapter("spotweb", access_class="K7")
    assert adapter.capabilities(ctx).rss and app.state.calls[-1]["params"]["page"] == "newznabapi"
    found = adapter.parse(adapter.search(ctx, C.SearchQuery(q="Expanse")))
    assert found and all((r.origin, r.protocol, r.adapter) == ("spotweb", "usenet", "spotweb") for r in found)
    assert adapter.resolve_download(ctx, found[0]).kind == "nzb"

    assert adapter.map_categories(["Beeld > Film", "Beeld > Serie", "Geluid", "Beeld", "5070"]) == [
        2000, 5000, 3000, 8000, 5070]
    assert adapter.unmapped == {"beeld": 1}
    spotje = ('<rss><channel><item><title>Mock.Spot.2024.1080p</title><guid>abc123@spot.net</guid>'
              '<link>https://indexer.example/index.php?page=getnzb&amp;messageid=abc123</link>'
              '<category>Beeld > Film</category></item></channel></rss>')
    r = adapter.parse(raw(spotje))[0]
    assert r.message_id == "abc123@spot.net" and r.categories == [2000] and r.release_key.startswith("mid:")

    # API-pad fout: Spotweb geeft zijn webpagina; inlogpagina: sleutel of account
    ctx, _ = make_ctx(via(app), options={"api_path": "/index.php"}, secrets={"api_key": "spot-test-key"})
    with pytest.raises(EngineError) as caught:
        adapter.parse(adapter.search(ctx, C.SearchQuery(q="Expanse")))
    assert caught.value.status == "error" and "API-pad" in str(caught.value)
    login = '<!DOCTYPE html><html><body><form class="loginform"><input type="password"></form></body></html>'
    assert status_of(lambda: adapter.parse(raw(login, "text/html"))) == "auth_error"
    assert status_of(lambda: adapter.parse(raw('<error code="100" description="Invalid API key"/>'))) == "auth_error"


# ------------------------------------------------------------------ RSS
RSS = """<rss version="2.0"><channel><title>feed</title>
<item><title>Mock.Film.2024.1080p.WEB-DL-MOCK</title><guid>n1</guid><link>https://feed.example/details/1</link>
 <enclosure url="https://feed.example/get/1.nzb" length="734003200" type="application/x-nzb"/>
 <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate><category>Movies > HD</category></item>
<item><title>Mock.Show.S01E02.720p-MOCK</title><guid>t1</guid>
 <link>magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&amp;dn=Mock.Show</link>
 <category>Anime</category></item>
<item><title>Mock.Show.S01E03.720p-MOCK</title><guid>t2</guid><link>/dl/3.torrent</link></item>
<item><title>Kwaad.1</title><link>javascript:alert(1)</link></item>
<item><title>Kwaad.2</title><link>file:///etc/passwd</link></item>
<item><title>Kwaad.3</title><enclosure url="data:text/html,x"/></item>
<item><guid>zonder-titel</guid><link>https://feed.example/get/9.nzb</link></item>
</channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Mock.Atom.2024.1080p-MOCK</title><id>a1</id>
<link rel="alternate" href="https://feed.example/details/a1"/>
<link rel="enclosure" type="application/x-bittorrent" href="https://feed.example/a1.torrent" length="2048"/>
<updated>2024-02-03T04:05:06Z</updated><category term="TV"/></entry></feed>"""


def test_rss_normaliseert_enclosure_magnet_en_link() -> None:
    adapter = A.get_adapter("rss", access_class="K1")
    nzb, magnet, relatief = adapter.parse(raw(RSS))  # de vier onbruikbare regels vervallen
    assert (nzb.protocol, nzb.download_url, nzb.info_url) == ("usenet", "https://feed.example/get/1.nzb",
                                                             "https://feed.example/details/1")
    assert nzb.size_bytes == 734003200 and nzb.publish_date.year == 2024 and nzb.categories == [2040]
    assert nzb.download_kind == "nzb" and nzb.native_categories == ["Movies > HD"]
    assert (magnet.protocol, magnet.download_url, magnet.download_kind) == ("torrent", None, "magnet")
    assert magnet.infohash_v1 == "0123456789abcdef0123456789abcdef01234567" and magnet.categories == [5070]
    assert (relatief.protocol, relatief.download_url, relatief.download_kind) == ("torrent", "/dl/3.torrent",
                                                                                  "torrent")
    atom = adapter.parse(raw(ATOM))[0]
    assert (atom.download_url, atom.info_url, atom.size_bytes) == ("https://feed.example/a1.torrent",
                                                                   "https://feed.example/details/a1", 2048)
    assert atom.categories == [5000] and atom.publish_date.month == 2


def test_rss_haalt_de_feed_op_en_zoekt_niet() -> None:
    adapter = A.get_adapter("rss", access_class="K1")
    ctx, requests = make_ctx(lambda request: reply(
        nz.torrent_bytes("x", "Mock.Show.S01E03.720p-MOCK") if request.url.path == "/dl/3.torrent" else RSS),
        url="https://feed.example/rss", secrets={})
    caps = adapter.capabilities(ctx)
    assert caps.rss and caps.search_modes == ()
    assert status_of(lambda: adapter.search(ctx, C.SearchQuery(q="x"))) == "category_error" and requests == []
    releases = adapter.parse(adapter.rss(ctx, [], 50))
    assert len(releases) == 3 and requests[0].url.path == "/rss" and adapter.health(ctx).status == "ok"
    # een relatief adres wordt pas bij het ophalen tegen het basisadres gelegd
    assert adapter.resolve_download(ctx, releases[2]).kind == "torrent" and requests[-1].url.path == "/dl/3.torrent"


# ------------------------------------------------------------------ JSON
JSON_MAP = {"items": "data.results.*", "path": "/api/v2/search", "query_param": "term", "params": {"sort": "date"},
            "categories": {"films": 2040}, "rss": True,
            "fields": {"title": "name", "guid": "id", "download": "links.torrent", "magnet": "links.magnet",
                       "size": "size", "seeders": "stats.0", "leechers": "stats.1", "category": "tags.*",
                       "date": "added", "infohash": "hash", "imdb_id": "imdb"}}
JSON_BODY = json.dumps({"data": {"results": [
    {"name": "Mock.Film.2024.1080p.WEB-DL-MOCK", "id": 17, "links": {"torrent": "/dl/17.torrent"},
     "size": "1.5 GiB", "stats": [40, 2], "tags": ["films", "raar"], "added": 1704103200,
     "hash": "ABCDEF0123456789ABCDEF0123456789ABCDEF01", "imdb": "1234567"},
    {"name": "Mock.Magnet.2024.720p-MOCK", "links": {"magnet": "magnet:?xt=urn:btih:" + "b" * 40}},
    {"name": {"geen": "tekst"}, "links": {"torrent": "/dl/x"}},
    "geen object", {"name": "Zonder.Link"},
]}})


def test_http_json_veldtoewijzing_zoeken_en_grenzen() -> None:
    adapter = A.get_adapter("http_json", mapping=JSON_MAP, access_class="K1")
    ctx, requests = make_ctx(lambda request: reply(JSON_BODY, content_type="application/json"), secrets={})
    film, magnet = adapter.parse(adapter.search(ctx, C.SearchQuery("tvsearch", q="mock", season=1, episode=2)))
    assert requests[0].url.path == "/api/v2/search" and dict(requests[0].url.params) == {
        "sort": "date", "term": "mock S01E02"}
    assert (film.guid, film.download_url, film.size_bytes, film.seeders, film.leechers) == (
        "17", "/dl/17.torrent", 1610612736, 40, 2)
    assert film.categories == [2040, 8000] and film.native_categories == ["films", "raar"]
    assert film.infohash_v1 == "abcdef0123456789abcdef0123456789abcdef01" and film.imdb_id == "tt1234567"
    assert film.publish_date.year == 2024 and (film.adapter, film.access_class) == ("http_json", "K1")
    assert magnet.download_kind == "magnet" and magnet.infohash_v1 == "b" * 40
    adapter.rss(ctx, [], 10)
    assert dict(requests[-1].url.params) == {"sort": "date"}

    diep = b'{"data":' * 40 + b"1" + b"}" * 40
    assert status_of(lambda: adapter.parse(raw(diep))) == "parse_error"
    assert status_of(lambda: adapter.parse(raw(b"geen json"))) == "parse_error"
    assert status_of(lambda: adapter.parse(raw(b" " * (4 * 1024 * 1024 + 1)))) == "too_large"
    veel = json.dumps({"data": {"results": [{"name": f"Mock.{i}", "links": {"torrent": f"/dl/{i}"}}
                                             for i in range(common.MAX_RESULTS + 50)]}})
    assert len(adapter.parse(raw(veel))) == common.MAX_RESULTS
    assert status_of(lambda: A.get_adapter("http_json").parse(raw("{}"))) == "error"  # nog niet ingericht


@pytest.mark.parametrize("mapping", [
    {"items": "a..b", "fields": {"title": "t"}}, {"items": "a", "fields": {"title": "$(rm -rf)"}},
    {"items": ".".join("a" * 9), "fields": {"title": "t"}}, {"items": "a", "fields": {"title": "t", "script": "x"}},
    {"items": "a", "fields": {"guid": "g"}}, {"items": "a", "fields": {"title": "t"}, "protocol": "ftp"},
    {"items": "a", "fields": {"title": "t"}, "path": "https://elders.example/x"},
    {"items": "a", "fields": {"title": "t"}, "path": "//elders.example/x"},
    {"items": "a", "fields": {"title": "t"}, "params": {"apikey": "geheim"}},
    {"items": "a", "fields": {"title": "t"}, "onbekend": 1}, {"items": "a", "fields": {"title": "t@href"}},
])
def test_ongeldige_veldtoewijzing_wordt_geweigerd(mapping: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        A.get_adapter("http_json", mapping=mapping)


# ------------------------------------------------------------------ XML
XML_MAP = {"items": "results.release", "protocol": "usenet",
           "fields": {"title": "name", "guid": "@id", "download": "nzb.@href", "size": "nzb.@bytes",
                      "category": "cats.cat", "date": "posted"}}
XML_BODY = """<?xml version="1.0"?><api xmlns:x="urn:x"><results>
<release id="r-1"><name>Mock.Film.2024.<b>1080p</b>.WEB-DL-MOCK</name><nzb href="https://indexer.example/n/1.nzb"
 bytes="2048"/><cats><cat>Movies/HD</cat><cat>5040</cat></cats><posted>2024-03-04T05:06:07+00:00</posted></release>
<release id="r-2"><name>Zonder.Download</name></release></results></api>"""


def test_http_xml_veldtoewijzing_met_attributen_en_strenge_grenzen() -> None:
    adapter = A.get_adapter("http_xml", mapping=XML_MAP, access_class="K3")
    (r,) = adapter.parse(raw(XML_BODY))
    assert (r.title, r.guid, r.download_url) == ("Mock.Film.2024.1080p.WEB-DL-MOCK", "r-1",
                                                 "https://indexer.example/n/1.nzb")
    assert (r.protocol, r.size_bytes, r.categories, r.download_kind) == ("usenet", 2048, [2040, 5040], "nzb")
    assert r.publish_date.day == 4 and r.adapter == "http_xml"
    diep = "<a>" * 40 + "</a>" * 40                   # dieper dan de grens van deze adapter (32), onder die van S1
    assert status_of(lambda: adapter.parse(raw(diep))) == "parse_error"
    breed = "<api><results>" + "<release/>" * 50_001 + "</results></api>"
    assert status_of(lambda: adapter.parse(raw(breed))) == "parse_error"
    entiteit = '<!DOCTYPE api [<!ENTITY a "x">]><api><results><release><name>&a;</name></release></results></api>'
    assert status_of(lambda: adapter.parse(raw(entiteit))) == "parse_error"
    with pytest.raises(ValueError):
        A.get_adapter("http_xml", mapping={"items": "@id", "fields": {"title": "name"}})


# ------------------------------------------------------------------ HTML
HTML_MAP = {"items": "table#res tr.release", "path": "/zoek", "fields": {
    "title": "td.title a", "download": "td.title a@href", "info": "a.info@href", "size": "td.size",
    "seeders": ".seeders", "date": "td.date", "category": "td.cat"}}
HTML_BODY = """<!doctype html><html><head><script>var x = "<tr class='release'>";</script></head><body>
<table id="andere"><tr class="release"><td class="title"><a href="/dl/0.torrent">Niet.Deze</a></td></tr></table>
<table id="res"><tr><th>Titel<th>Grootte
<tr class="release odd"><td class="title"><a href="/dl/1.torrent"> Mock.Film.2024
  1080p <script>alert(1)</script><b>WEB-DL</b></a><a class="info" href="https://indexer.example/t/1">i</a>
 <td class="size">1.0 GiB<td class="seeders">5<td class="date">2024-01-01<td class="cat">films
<tr class="release"><td class="title"><a href="magnet:?xt=urn:btih:cccccccccccccccccccccccccccccccccccccccc">
 Mock.Magnet.2024</a><br><img src="x"><td class="seeders">1,234
</table></body></html>"""


def test_html_selectoren_zonder_uitvoering() -> None:
    adapter = A.get_adapter("html", mapping=HTML_MAP, access_class="K1")
    ctx, requests = make_ctx(lambda request: reply(HTML_BODY, content_type="text/html"), access_class="K1",
                             secrets={})
    film, magnet = adapter.parse(adapter.search(ctx, C.SearchQuery(q="mock film")))
    assert requests[0].url.path == "/zoek" and requests[0].url.params["q"] == "mock film"
    assert (film.title, film.download_url, film.info_url) == ("Mock.Film.2024 1080p WEB-DL", "/dl/1.torrent",
                                                              "https://indexer.example/t/1")
    assert (film.size_bytes, film.seeders, film.categories) == (1024**3, 5, [2000])
    assert film.publish_date.year == 2024 and film.native_categories == ["films"]
    assert (magnet.download_kind, magnet.seeders, magnet.infohash_v1) == ("magnet", 1234, "c" * 40)
    assert adapter.limits().per_host == 1 and adapter.limits().min_interval_s >= 2

    for klasse in ("K4", "K5", "K6"):  # alleen toegestane openbare bronnen
        dicht, verzoeken = make_ctx(lambda request: reply(HTML_BODY), access_class=klasse, secrets={})
        assert status_of(lambda dicht=dicht: adapter.search(dicht, C.SearchQuery(q="x"))) == "blocked_by_policy"
        assert verzoeken == []
    assert status_of(lambda: adapter.parse(raw(b"<p>" + b"x" * html.MAX_BODY))) == "too_large"
    assert status_of(lambda: adapter.parse(raw("<div>" * 200))) == "parse_error"
    assert status_of(lambda: adapter.parse(raw("<i></i>" * (html.MAX_NODES + 1)))) == "parse_error"
    assert adapter.parse(raw("<ul>" + "<li>x" * 5000 + "</ul>")) == []  # weggelaten sluittags nesten niet


def test_html_tijdgrens_en_ongeldige_selectoren(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = A.get_adapter("html", mapping=HTML_MAP, access_class="K1")
    ticks = iter(range(0, 1000, 5))
    monkeypatch.setattr(html.time, "monotonic", lambda: next(ticks))
    assert status_of(lambda: adapter.parse(raw(HTML_BODY))) == "definition_limit"
    for selector in ("tr > td", "a[href]", "a:nth-child(2)", "tr, td", "*", "a#x#y", "", " ".join("a" * 9)):
        with pytest.raises(ValueError):
            A.get_adapter("html", mapping={"items": selector, "fields": {"title": "a"}})
    with pytest.raises(ValueError):
        A.get_adapter("html", mapping={"items": "tr@href", "fields": {"title": "a"}})


# ------------------------------------------------------------------ authenticatie
def test_auth_sleutel_kop_en_cookie_uit_de_kluis() -> None:
    adapter = A.get_adapter("rss", access_class="K2")

    def sent(options: dict[str, Any], secrets: dict[str, str]) -> httpx.Request:
        ctx, requests = make_ctx(lambda request: reply(RSS), options=options, secrets=secrets)
        adapter.rss(ctx, [], 1)
        return requests[0]

    assert "cookie" not in sent({}, {}).headers and not sent({}, {}).url.params  # standaard: geen geheim
    assert sent({"auth": "api_key"}, {"api_key": KEY}).url.params["apikey"] == KEY
    assert sent({"auth": "api_key", "auth_name": "r"}, {"api_key": KEY}).url.params["r"] == KEY
    assert sent({"auth": "header"}, {"header": KEY}).headers["x-api-key"] == KEY
    assert sent({"auth": "header", "auth_name": "Authorization"}, {"header": KEY}).headers["authorization"] == KEY
    assert sent({"auth": "cookie_door_gebruiker"}, {"cookie": "uid=7; pass=abc"}).headers["cookie"] \
        == "uid=7; pass=abc"
    assert sent({"auth": "cookie_door_gebruiker", "auth_name": "sessie"}, {"cookie": "abc"}).headers["cookie"] \
        == "sessie=abc"

    def refused(options: dict[str, Any], secrets: dict[str, str]) -> None:
        ctx, requests = make_ctx(lambda request: reply(RSS), options=options, secrets=secrets)
        assert status_of(lambda: adapter.rss(ctx, [], 1)) == "auth_error" and requests == []

    refused({"auth": "api_key"}, {})                                       # geheim ontbreekt
    refused({"auth": "login_formulier"}, {"cookie": "x"})                  # niet ondersteund: geen omzeiling
    refused({"auth": "cookie_door_gebruiker"}, {"cookie": "a=b\r\nX-Kwaad: 1"})
    refused({"auth": "cookie_door_gebruiker"}, {"cookie": "abc"})          # losse waarde zonder naam
    refused({"auth": "header", "auth_name": "X Kwaad\n"}, {"header": KEY})
    assert adapter.validate({"slug": "a", "url": BASE, "auth": "header"}).options["auth"] == "header"
    with pytest.raises(ValueError):
        adapter.validate({"slug": "a", "url": BASE, "api_key": KEY})       # geen geheim in de configuratie


def test_geheim_staat_nooit_in_een_fout_of_weergave() -> None:
    adapter = A.get_adapter("newznab")
    ctx, _ = make_ctx(lambda request: reply(f"fout bij {request.url}", 500, "text/plain"))
    with pytest.raises(EngineError) as caught:
        adapter.search(ctx, C.SearchQuery(q="x"))
    assert KEY not in str(caught.value) and KEY not in repr(caught.value.error)
    assert KEY not in repr(adapter.authenticate(ctx)) and KEY not in repr(ctx)
    ctx, _ = make_ctx(lambda request: reply(f'<error code="100" description="bad key {KEY}"/>'))
    with pytest.raises(EngineError) as caught:
        adapter.search(ctx, C.SearchQuery(q="x"))
    assert caught.value.status == "auth_error" and KEY not in str(caught.value)


# ------------------------------------------------------------------ categorieën en veldwaarden
def test_categorietoewijzing_met_eigen_tabel_en_telling() -> None:
    adapter = A.get_adapter("rss", category_map={"Speelfilms": 2040, "kids": 5000})
    assert adapter.map_categories(["Speelfilms", "TV > HD", "tv:anime", "Kids", "5045", "Onbekend", "onbekend",
                                   "other", "99999"]) == [2040, 5040, 5070, 5000, 5045, 8000]
    assert adapter.unmapped == {"onbekend": 2, "99999": 1}
    for i in range(common.MAX_UNMAPPED + 50):  # de telling groeit niet onbegrensd
        adapter.map_categories([f"x{i}"])
    assert len(adapter.unmapped) == common.MAX_UNMAPPED


def test_veldwaarden_worden_begrensd_en_veilig_gelezen() -> None:
    assert common.parse_size("700 MB") == 700 * 1024**2 and common.parse_size("1,024") == 1024
    assert common.parse_size("groot") is None and common.parse_size("9" * 40) is None
    assert common.parse_date("gisteren") is None and common.parse_date("2024-01-01").tzinfo is not None
    assert common.to_int("-1") is None and common.to_int("1e400") is None and common.to_int("12.0") == 12
    assert common.clean_text("a\x00b\n\tc" + "x" * 900) == "a b c" + "x" * 495
    for kwaad in ("javascript:alert(1)", "java\nscript:alert(1)", "file:///etc/passwd", "data:x", "ftp://h/x",
                  "http:///pad", "C:\\x", "x" * 5000, ""):
        assert common.clean_link(kwaad) is None, kwaad
    assert common.clean_link(" /dl/1?a=b ") == "/dl/1?a=b"
    assert common.strip_params("https://h/api?t=get&id=1&APIKEY=x&apikey=y", frozenset({"apikey"})) \
        == "https://h/api?t=get&id=1"
