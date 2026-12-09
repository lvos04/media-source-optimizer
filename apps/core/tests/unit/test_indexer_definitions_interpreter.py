"""Interpreter met budget en de adapter ``definition`` (architectuur §4.3, dreigingsmodel §4.1, §4.5, §4.6):
uitlezen van HTML, JSON en XML, filters, budgetten, de HTML-vectoren van het testlab, en de eigenschap dat er nooit
een verzoek buiten de gedeclareerde hosts gaat. Zonder database; het netwerk is een nep-transport."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from msomocks import newznab as nz

from mso.features.indexer_definitions import interpreter as I
from mso.features.indexer_definitions import parser as P
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine.adapters.definition import DefinitionAdapter
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.ratelimit import IndexerLimiter

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie"
GELDIG = (VECTOREN / "yaml" / "def_geldig.yaml").read_text(encoding="utf-8")
BASIS = "https://indexer.testlab.invalid"
PAGINA = (
    b'<!doctype html><html><body><table>'
    b'<tr class="release"><td class="title"><a href="/get?id=1">Mock.Film.2024.1080p.WEB-DL-MOCK</a></td>'
    b'<td class="size">1.5 GiB</td><td class="seeders">1.234</td><td class="date">2024-01-05</td>'
    b'<td class="cat">films</td>'
    b'<tr class="release"><td class="title"><a href="magnet:?xt=urn:btih:' + b"a" * 40 + b'">Mock.Serie.S01E02</a>'
    b'<td class="size">700 MB<td class="seeders">7<td class="date">geen datum<td class="cat">onbekend</tr>'
    b'<tr class="kop"><td class="title"><a href="/x">geen resultaat</a></td></tr>'
    b'</table></body></html>')


def definitie(**vervang: str) -> P.Definition:
    tekst = GELDIG
    for oud, nieuw in vervang.items():
        assert oud in tekst
        tekst = tekst.replace(oud, nieuw)
    return P.parse(tekst)


def context(handler: Any, *, url: str = BASIS, access_class: str = "K1", geheim: str | None = None,
            opties: dict[str, Any] | None = None) -> tuple[C.AdapterContext, list[httpx.Request]]:
    verzoeken: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        verzoeken.append(request)
        return handler(request)

    ctx = C.AdapterContext(
        "definition:proef", C.IndexerConfig("proef", url, opties or {}), access_class=access_class,
        limiter=IndexerLimiter(), breakers=Breakers(), secret_source=lambda naam: geheim,
        fetch_options={"transport": httpx.MockTransport(handle), "resolver": lambda h, p: ["93.184.216.34"]})
    return ctx, verzoeken


def antwoord(body: bytes, status: int = 200, soort: str = "text/html") -> httpx.Response:
    return httpx.Response(status, headers={"content-type": soort}, content=iter([body]))


# ------------------------------------------------------------------ uitlezen
def test_html_wordt_gelezen_met_selectoren_en_filters() -> None:
    rijen = I.extract(definitie(), PAGINA)
    assert rijen == [
        {"title": "Mock.Film.2024.1080p.WEB-DL-MOCK", "download": "/get?id=1", "size": "1.5 GiB", "seeders": "1.234",
         "date": "2024-01-05T00:00:00+00:00", "category": "films"},
        {"title": "Mock.Serie.S01E02", "download": "magnet:?xt=urn:btih:" + "a" * 40, "size": "700 MB",
         "seeders": "7", "category": "onbekend"},  # onleesbare datum: het veld vervalt, de rij blijft
    ]


def test_selectoren_combinators_en_attributen() -> None:
    wortel = I.parse_html(b'<div id="a"><p class="x y">een<span>twee</span></p><p>drie</p><ul><li>1<li data-k="v w">2'
                          b'</ul><script>document.write("nooit")</script></div>', I.Budget())

    def kies(selector: str) -> list[str]:
        return [I.text_of(e, I.Budget()) for e in I.select([wortel], P.compile_selector(selector), I.Budget())]

    assert kies("p") == ["eentwee", "drie"]  # tekst zoals een browser haar samenvoegt
    assert kies("div#a > p.x.y span") == ["twee"]
    assert kies("div > span") == []
    assert kies("p:first-child") == ["eentwee"] and kies("p:nth-child(2)") == ["drie"]
    assert kies("li:last-child") == ["2"] and kies("li[data-k~='w']") == ["2"] and kies("li[data-k^=v]") == ["2"]
    assert kies("li[data-k$='x']") == [] and kies("*[data-k]") == ["2"]
    assert kies("script") == [""] and kies("div") == ["eentweedrie12"]  # code is nooit tekst


def test_json_en_xml_worden_met_paden_gelezen() -> None:
    js = P.parse(GELDIG.replace('    - path: "html?q={{ .Keywords }}"',
                                '    - path: "json?q={{ .Keywords }}"\n      response: {type: json}')
                 .replace("selector: tr.release", "selector: data.results")
                 .replace("selector: td.title a\n      attribute: href", "selector: links.0")
                 .replace("selector: td.title a", "selector: naam").replace("selector: td.size", "selector: grootte")
                 .replace("selector: td.seeders", "selector: s").replace("selector: td.date", "selector: datum")
                 .replace("selector: td.cat", "selector: cat"))
    body = json.dumps({"data": {"results": [
        {"naam": "Mock.A", "links": ["https://indexer.testlab.invalid/a.torrent"], "grootte": 1024, "s": 3,
         "datum": "2024-02-03", "cat": "series"},
        {"naam": {"genest": "telt niet"}, "links": ["x"]}, "geen rij"]}}).encode()
    assert I.extract(js, body) == [{"title": "Mock.A", "download": "https://indexer.testlab.invalid/a.torrent",
                                    "size": "1024", "seeders": "3", "date": "2024-02-03T00:00:00+00:00",
                                    "category": "series"}]
    assert I.extract(js, b'{"data": 5}') == []
    with pytest.raises(EngineError) as fout:
        I.extract(js, b"{" * 100000)
    assert fout.value.status == "parse_error"

    xml = P.parse(GELDIG.replace('    - path: "html?q={{ .Keywords }}"',
                                 '    - path: "rss?q={{ .Keywords }}"\n      response: {type: xml}')
                  .replace("selector: tr.release", "selector: rss.channel.item")
                  .replace("selector: td.title a\n      attribute: href", "selector: enclosure\n      attribute: url")
                  .replace("selector: td.title a", "selector: title").replace("selector: td.size", "selector: size")
                  .replace("selector: td.seeders", "selector: seeders").replace("selector: td.date", "selector: d")
                  .replace("selector: td.cat", "selector: category"))
    feed = (b'<rss xmlns:t="urn:x"><channel><item><title> Mock.B </title><enclosure url="/b.torrent"/>'
            b'<t:seeders>9</t:seeders></item><item><enclosure url="/zonder-titel"/></item></channel></rss>')
    assert I.extract(xml, feed) == [{"title": "Mock.B", "download": "/b.torrent", "seeders": "9"}]
    with pytest.raises(EngineError) as fout:
        I.extract(xml, b'<!DOCTYPE r [<!ENTITY a "b">]><rss>&a;</rss>')
    assert fout.value.status == "parse_error"


def test_filters_uit_de_vaste_lijst() -> None:
    def pas(waarde: str, *filters: dict[str, Any]) -> str:
        return I.apply_filters(waarde, P._filters(list(filters), "proef"), I.Budget())

    assert pas("  a b ", {"name": "trim"}) == "a b"
    assert pas("1,5 GB", {"name": "replace", "args": [",", "."]}) == "1.5 GB"
    assert pas("x", {"name": "append", "args": "!"}, {"name": "prepend", "args": "¡"}) == "¡x!"
    assert pas("a b&c", {"name": "urlencode"}) == "a%20b%26c"
    assert pas("a|b|c", {"name": "split", "args": ["|", -1]}) == "c"
    assert pas("a", {"name": "split", "args": ["|", 3]}) == ""
    assert pas("Grootte: 12 GB", {"name": "regexp", "args": r"(\d+) GB"}) == "12"
    assert pas("geen", {"name": "regexp", "args": r"(\d+) GB"}) == ""
    assert pas("05/01/2024", {"name": "dateparse", "args": "02/01/2006"}) == "2024-01-05T00:00:00+00:00"
    assert pas("1704412800", {"name": "dateparse", "args": "unix"}) == "2024-01-05T00:00:00+00:00"
    assert pas("Fri, 05 Jan 2024 10:00:00 +0100", {"name": "dateparse", "args": "Mon, 02 Jan 2006 15:04:05 -0700"}) \
        == "2024-01-05T10:00:00+01:00"
    assert pas("99999999999999999999", {"name": "dateparse", "args": "unix"}) == ""
    with pytest.raises(EngineError) as fout:  # uitvoer per veld is begrensd
        pas("a" * 1500, {"name": "replace", "args": ["a", "aaaa"]})
    assert fout.value.status == "definition_limit"


# ------------------------------------------------------------------ budgetten
def test_budget_breekt_af_met_definition_limit() -> None:
    defn = definitie()
    for body, budget in [
        (b"x" * (I.MAX_INPUT + 1), None),                                              # invoer
        (b"<br>" * (I.MAX_DOM_NODES + 10), None),                                      # knopen
        (PAGINA, I.Budget(steps=50)),                                                  # stappen
        (PAGINA, I.Budget(seconds=1.0, clock=iter(range(0, 10**9, 5)).__next__)),      # tijd
    ]:
        with pytest.raises(EngineError) as fout:
            I.extract(defn, body, budget=budget)
        assert fout.value.status == "definition_limit"
    veel = b"<table>" + b'<tr class="release"><td class="title"><a href="/g">t</a></td></tr>' * (I.MAX_ROWS + 50)
    assert len(I.extract(defn, veel)) == I.MAX_ROWS  # uitvoer: niet meer dan de grens


def test_vijandige_html_blijft_binnen_tijd_en_geeft_een_vaste_klasse() -> None:
    defn = definitie()
    diep = (VECTOREN / "html" / "diep.html").read_bytes()
    start = time.perf_counter()
    with pytest.raises(EngineError) as fout:
        I.extract(defn, diep)
    assert fout.value.status == "parse_error"
    for body in (b"</td>" * 200000, b"<a " + b'x="1" ' * 200000 + b">", b"<!--" * 100000, b"<![CDATA[" * 50000,
                 b"<tr class=release>" * 40000, b"&#x110000;&bogus;" * 20000, bytes(range(256)) * 2000):
        try:
            I.extract(defn, body)
        except EngineError as exc:
            assert exc.status in ("definition_limit", "parse_error")
    assert time.perf_counter() - start < 30


def test_eigenschap_willekeurige_paginas_eindigen_binnen_het_budget() -> None:
    rng = random.Random(42)
    defn = definitie()
    stukken = [b"<tr class='release'>", b"<td class='title'>", b"<a href='/x'>", b"titel", b"</a>", b"</td>", b"</tr>",
               b"<table>", b"</table>", b"<script>", b"</script>", b"<", b">", b"&amp;", b"\x00", b"<td class=size>",
               b"1 GB", b"<div>", b"</div>", b"<!--", b"-->"]
    for _ in range(300):
        body = b"".join(rng.choice(stukken) for _ in range(rng.randrange(0, 400)))
        start = time.perf_counter()
        try:
            rijen = I.extract(defn, body)
        except EngineError as exc:
            assert exc.status in ("definition_limit", "parse_error")
        else:
            assert len(rijen) <= I.MAX_ROWS
            assert all(isinstance(v, str) and len(v) <= I.MAX_FIELD_CHARS for r in rijen for v in r.values())
        assert time.perf_counter() - start < I.MAX_SECONDS + 1.0


# ------------------------------------------------------------------ verzoek bouwen
def test_plaatshouders_worden_vervangen_en_gecodeerd() -> None:
    defn = P.parse(GELDIG.replace("type: public", "type: public\nsettings:\n  - {name: sortering, type: text, "
                                  "default: datum}\n  - {name: vrij, type: checkbox}").replace(
        '"html?q={{ .Keywords }}"',
        '"zoek/{{ .Config.sortering }}?q={{ .Keywords }}{{ if .Query.Season }}&s={{ .Query.Season }}{{ else }}'
        '&alles=1{{ end }}&c={{ .Categories }}"').replace(
        "  rows:", "  inputs:\n    imdb: \"{{ .Query.IMDBIDShort }}\"\n    vrij: \"{{ .Config.vrij }}\"\n"
        "    vast: 1\n  rows:"))
    vraag = C.SearchQuery(kind="movie", q="a/b ../../x?y=1&z #", imdb_id="tt0123456", categories=(2000,))
    url, params, hosts = I.build_request(defn, BASIS, vraag, {})
    assert url == BASIS + "/zoek/datum?q=a%2Fb%20..%2F..%2Fx%3Fy%3D1%26z%20%23&alles=1&c=films"
    assert params == {"imdb": "0123456", "vast": "1"} and hosts == {"indexer.testlab.invalid"}
    url, params, _ = I.build_request(defn, BASIS, C.SearchQuery(q="x", season=2, categories=(5040,)),
                                     {"sortering": "https://kwaad.testlab.invalid/", "vrij": True})
    assert url == BASIS + "/zoek/https%3A%2F%2Fkwaad.testlab.invalid%2F?q=x&s=2&c=series"
    assert params == {"vrij": "1", "vast": "1"}


def test_adres_buiten_de_definitie_wordt_geweigerd() -> None:
    defn = definitie()
    with pytest.raises(EngineError) as fout:
        I.build_request(defn, "https://ander.testlab.invalid", C.SearchQuery(q="x"), {})
    assert fout.value.status == "blocked_by_policy"
    # eigen beheer (K7): alleen het door de beheerder ingevoerde adres telt mee
    url, _, hosts = I.build_request(defn, "http://192.168.1.20:9117", C.SearchQuery(q="x"), {}, "K7")
    assert url == "http://192.168.1.20:9117/html?q=x" and hosts == {"indexer.testlab.invalid", "192.168.1.20"}
    assert I.own_url("javascript:alert(1)", BASIS, defn.hosts) is None
    assert I.own_url("http://indexer.testlab.invalid/x", BASIS, defn.hosts) is None          # https → http
    assert I.own_url("//kwaad.testlab.invalid/x", BASIS, defn.hosts) is None
    assert I.own_url("https://u:p@indexer.testlab.invalid/x", BASIS, defn.hosts) is None
    assert I.own_url("/get?id=1", BASIS, defn.hosts) == BASIS + "/get?id=1"


# ------------------------------------------------------------------ de adapter
def test_adapter_zoekt_leest_en_zet_om_naar_het_resultaatmodel() -> None:
    adapter = DefinitionAdapter(definitie())
    torrent = nz.torrent_bytes("mock-1", "Mock.Film.2024.1080p.WEB-DL-MOCK")
    ctx, verzoeken = context(lambda r: antwoord(torrent, soort="application/x-bittorrent") if r.url.path == "/get"
                             else antwoord(PAGINA))
    assert C.ADAPTERS["definition"] is DefinitionAdapter
    caps = adapter.capabilities(ctx)
    assert caps.search_modes == ("search",) and caps.categories == (2040, 5040)
    film, serie = adapter.parse(adapter.search(ctx, C.SearchQuery(q="mock film")))
    assert str(verzoeken[0].url).endswith("/html?q=mock%20film")
    assert verzoeken[0].headers["host"] == "indexer.testlab.invalid"
    assert (film.title, film.download_url, film.size_bytes, film.seeders) == (
        "Mock.Film.2024.1080p.WEB-DL-MOCK", BASIS + "/get?id=1", int(1.5 * 1024**3), 1234)
    assert film.categories == [2040] and film.native_categories == ["films"] and film.publish_date.year == 2024
    assert (film.adapter, film.access_class, film.download_kind, film.protocol) == (
        "definition", "K1", "torrent", "torrent")
    assert film.definition_version == f"0:{adapter.definition.sha256[:12]}" and film.parsed is not None
    assert serie.download_kind == "magnet" and serie.categories == [8000] and serie.size_bytes == 700 * 1024**2
    assert film.guid != serie.guid and adapter.health(ctx).status == "ok"
    assert adapter.resolve_download(ctx, serie).magnet == serie.download_url
    opgehaald = adapter.resolve_download(ctx, film)
    assert opgehaald.kind == "torrent" and verzoeken[-1].url.path == "/get" and verzoeken[-1].url.params["id"] == "1"
    assert opgehaald.body == torrent


def test_adapter_keurt_het_downloadbestand_net_als_de_andere_adapters() -> None:
    """Audit N5 (N5): ``resolve_download`` van de definitie-adapter gebruikt de keuring van ``BaseAdapter``:
    soortcontrole van NZB/.torrent, de releasepoort en de validatie van een magnet (ook uit een doorverwijzing)."""
    adapter = DefinitionAdapter(definitie())
    antwoorden: dict[str, Any] = {}
    ctx, _ = context(lambda r: antwoorden["get"] if r.url.path == "/get" else antwoord(PAGINA))
    film, serie = adapter.parse(adapter.search(ctx, C.SearchQuery(q="mock film")))

    def weigert(release: Any) -> EngineError:
        with pytest.raises(EngineError) as fout:
            adapter.resolve_download(ctx, release)
        return fout.value

    antwoorden["get"] = antwoord(b"<html>log eerst in</html>")                    # geen .torrent
    assert weigert(film).status in ("parse_error", "blocked_by_policy")
    antwoorden["get"] = antwoord(nz.torrent_bytes("x", film.title, files=[("setup.exe", 4096)]),
                                 soort="application/x-bittorrent")                # uitvoerbare inhoud: releasepoort
    fout = weigert(film)
    assert fout.status == "blocked_by_policy" and "setup.exe" not in str(fout)
    antwoorden["get"] = httpx.Response(302, headers={"location": "magnet:?xt=urn:btih:geen-geldige-hash"})
    assert weigert(film).status in ("parse_error", "error")                       # onleesbare magnet: geweigerd
    goed = "magnet:?xt=urn:btih:" + "b" * 40
    antwoorden["get"] = httpx.Response(302, headers={"location": goed})
    assert adapter.resolve_download(ctx, film).magnet == goed
    film.infohash_v1 = "c" * 40                                                   # andere identiteit dan aangekondigd
    antwoorden["get"] = httpx.Response(302, headers={"location": goed})
    assert weigert(film).status == "parse_error"
    serie.download_url = "magnet:?dn=zonder-hash"                                 # ook een magnet uit de pagina zelf
    assert weigert(serie).status == "parse_error"
    usenet = DefinitionAdapter(definitie())
    nzb = C.EngineRelease(protocol="usenet", source_id="definition:proef", origin="direct", title="Mock.Film.2024",
                          guid="g", download_url=BASIS + "/get?id=9", access_class="K1")
    antwoorden["get"] = httpx.Response(302, headers={"location": goed})
    with pytest.raises(EngineError) as geen_nzb:
        usenet.resolve_download(ctx, nzb)
    assert geen_nzb.value.status == "parse_error"                                 # magnet in plaats van een NZB
    antwoorden["get"] = antwoord(b"geen nzb")
    with pytest.raises(EngineError):
        usenet.resolve_download(ctx, nzb)


def test_adapter_stuurt_het_geheim_alleen_naar_de_eigen_host() -> None:
    defn = definitie(**{"type: public": "type: public\nlogin: {method: apikey, name: apikey}"})
    adapter = DefinitionAdapter(defn)
    assert adapter.auth_spec() == C.AuthSpec("api_key", ("apikey",), "query", "apikey")
    ctx, verzoeken = context(lambda r: antwoord(PAGINA), geheim="kluis-Sleutel-1234567890", access_class="K2")
    adapter.parse(adapter.search(ctx, C.SearchQuery(q="x")))
    assert verzoeken[0].url.params["apikey"] == "kluis-Sleutel-1234567890"
    leeg, _ = context(lambda r: antwoord(PAGINA), access_class="K2")
    with pytest.raises(EngineError) as fout:
        adapter.search(leeg, C.SearchQuery(q="x"))
    assert fout.value.status == "auth_error"
    assert "apikey" not in [f.name for f in adapter.config_schema().fields]  # geheimen staan nooit in de configuratie


def test_adapter_weigert_k8_vreemde_host_en_ontbrekende_definitie() -> None:
    adapter = DefinitionAdapter(definitie())
    for klasse, url in (("K8", BASIS), ("K1", "https://ander.testlab.invalid")):
        ctx, verzoeken = context(lambda r: antwoord(PAGINA), access_class=klasse, url=url)
        with pytest.raises(EngineError) as fout:
            adapter.search(ctx, C.SearchQuery(q="x"))
        assert fout.value.status == "blocked_by_policy" and verzoeken == []
    los = DefinitionAdapter()
    with pytest.raises(EngineError) as fout:
        los.parse(C.RawPage("x", PAGINA))
    assert fout.value.status == "blocked_by_policy"
    assert los.auth_spec().kind == "none"


def test_html_vectoren_interne_link_xss_en_challenge() -> None:
    adapter = DefinitionAdapter(definitie())
    ctx, verzoeken = context(lambda r: antwoord(PAGINA))
    adapter.capabilities(ctx)
    for naam, klasse in (("interne_link.html", "blocked_by_policy"), ("challenge.html", "challenge_required")):
        with pytest.raises(EngineError) as fout:
            adapter.parse(C.RawPage("definition:proef", (VECTOREN / "html" / naam).read_bytes()))
        assert fout.value.status == klasse
    xss = (VECTOREN / "html" / "xss_titel.html").read_bytes()
    [rij] = I.extract(adapter.definition, xss)
    assert rij["title"] == "Mock.Release"  # als tekst behandeld: geen script, geen opmaak
    with pytest.raises(EngineError):       # de javascript:-link komt nooit in een resultaat
        adapter.parse(C.RawPage("definition:proef", xss))
    kwaad = C.EngineRelease("torrent", "definition:proef", "direct", "t", "g",
                            download_url="http://169.254.169.254/latest/meta-data/")
    with pytest.raises(EngineError) as fout:
        adapter.resolve_download(ctx, kwaad)
    assert fout.value.status == "blocked_by_policy" and verzoeken == []
    gemengd = PAGINA.replace(b'href="/get?id=1"', b'href="https://kwaad.testlab.invalid/get"')
    assert [r.title for r in adapter.parse(C.RawPage("definition:proef", gemengd))] == ["Mock.Serie.S01E02"]


def test_eigenschap_nooit_een_verzoek_buiten_de_gedeclareerde_hosts() -> None:
    """Willekeurige (geldige) definities en willekeurige zoekvragen: elk verzoek gaat naar een gedeclareerde host,
    of er gaat geen verzoek uit."""
    rng = random.Random(2026)
    tekens = "abc/:.@#?&=%\\ {}'\"<>-_~é\n"
    paden = ['"html?q={{ .Keywords }}"', '"a/{{ .Keywords }}/b"',
             '"https://indexer.testlab.invalid/z?q={{ .Query.Q }}"',
             '"zoek{{ if .Keywords }}/{{ .Keywords }}{{ end }}"', '"x?c={{ .Categories }}&i={{ .Query.IMDBID }}"',
             '"https://kwaad.testlab.invalid/{{ .Keywords }}"', '"//kwaad.testlab.invalid/"', '"{{ .Keywords }}"',
             '"https://indexer.testlab.invalid.kwaad.testlab.invalid/"', '"\\\\\\\\kwaad.testlab.invalid/x"']
    geldig = verzoeken_totaal = 0
    for _ in range(400):
        tekst = GELDIG.replace('"html?q={{ .Keywords }}"', rng.choice(paden))
        try:
            defn = P.parse(tekst)
        except P.DefinitionRejected:
            continue
        geldig += 1
        adapter = DefinitionAdapter(defn)
        ctx, verzoeken = context(lambda r: antwoord(PAGINA))
        vraag = C.SearchQuery(q="".join(rng.choice(tekens) for _ in range(rng.randrange(0, 30))),
                              imdb_id=rng.choice([None, "tt1", "//kwaad.testlab.invalid", "@kwaad.testlab.invalid"]))
        try:
            adapter.parse(adapter.search(ctx, vraag))
        except EngineError:
            pass
        verzoeken_totaal += len(verzoeken)
        assert all(r.headers["host"] == "indexer.testlab.invalid" and r.url.scheme == "https" for r in verzoeken)
    assert geldig > 100 and verzoeken_totaal > 100
