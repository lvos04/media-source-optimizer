"""Protocoladapters (spoor S2) tegen de vijandige vectoren (``tests/vectoren/ie``) en de kwaadaardige simulator
(``msomocks.indexer_lab``) uit S8: XXE, bommen, interne links, malafide bestanden en defecte bronnen worden
afgewezen met een vaste foutklasse, zonder verzoek naar binnen en zonder andere indexers te raken."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from msomocks import indexer_lab as lab
from msomocks import newznab as nz
from test_indexer_adapters_protocols import BASE, HTML_MAP, KEY, make_ctx, raw, reply, status_of, via

from mso.features.indexer_engine import adapters as A
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import FAILURE_STATUSES, EngineError
from mso.features.indexer_engine.ratelimit import IndexerLimiter

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie"
MANIFEST = {v["bestand"]: v for v in json.loads((VECTOREN / "manifest.json").read_text())["vectoren"]}
VECTOR_MAP = {"items": "tr.release", "fields": {**HTML_MAP["fields"], "info": "td.title a@href"}}
JSON_MAP = {"items": "results.*", "fields": {"title": "title", "guid": "guid", "download": "link"}}
XML_MAP = {"items": "channel.item", "fields": {"title": "title", "guid": "guid", "download": "link"}}
FEED_ADAPTERS = ("newznab", "torznab", "spotweb", "rss")


def vector(name: str) -> bytes:
    return (VECTOREN / name).read_bytes()


def by(formaat: str, verwacht: str) -> list[str]:
    return sorted(n for n, v in MANIFEST.items() if v["formaat"] == formaat and v["verwacht"] == verwacht)


def adapter_for(name: str) -> C.Adapter:
    mapping = {"http_xml": XML_MAP, "http_json": JSON_MAP, "html": VECTOR_MAP}.get(name)
    return A.get_adapter(name, access_class="K1", **({"mapping": mapping} if mapping else {}))


def release(protocol: str, url: str | None, **extra: Any) -> C.EngineRelease:
    return C.EngineRelease(protocol=protocol, source_id="direct:demo", origin="direct", guid="g-1",
                           title="Mock.Film.2024.1080p.WEB-DL-MOCK", download_url=url, **extra)


# ------------------------------------------------------------------ T §4.4 en §4.5: XXE en bommen
@pytest.mark.parametrize("bestand", by("xml", "parse_error"))
@pytest.mark.parametrize("naam", (*FEED_ADAPTERS, "http_xml"))
def test_xxe_dtd_en_xml_bommen_zijn_parse_error(naam: str, bestand: str, monkeypatch: pytest.MonkeyPatch) -> None:
    body, adapter, opened = vector(bestand), adapter_for(naam), []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        opened.append(args)
        raise OSError("geen bestandstoegang in deze test")

    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", refuse)
        with pytest.raises(EngineError) as caught:
            adapter.parse(raw(body))
    assert caught.value.status == "parse_error" and opened == []  # geen bestandstoegang vanuit de parser


def test_diepe_nesting_in_json_en_html_en_de_challengepagina() -> None:
    assert MANIFEST["json/diep.json"]["verwacht"] == MANIFEST["html/diep.html"]["verwacht"] == "parse_error"
    assert status_of(lambda: adapter_for("http_json").parse(raw(vector("json/diep.json")))) == "parse_error"
    assert status_of(lambda: adapter_for("html").parse(raw(vector("html/diep.html")))) == "parse_error"
    assert status_of(lambda: adapter_for("html").parse(raw(vector("html/challenge.html")))) == "challenge_required"


def test_nzb_met_entiteit_wordt_geweigerd_ook_achter_de_gewone_nzb_kop() -> None:
    adapter = adapter_for("newznab")
    kop = b'<!DOCTYPE nzb PUBLIC "-//newzBin//DTD NZB 1.1//EN" "http://www.newzbin.com/DTD/nzb/nzb-1.1.dtd">'
    dubbel = kop + vector("nzb/xxe.nzb")           # eerst de onschuldige kop, daarna een DTD met entiteit
    for body in (vector("nzb/xxe.nzb"), dubbel):
        ctx, requests = make_ctx(lambda request, body=body: reply(body, content_type="application/x-nzb"))
        assert status_of(lambda ctx=ctx: adapter.resolve_download(ctx, release("usenet", f"{BASE}/get/1"))) \
            == "parse_error"
        assert len(requests) == 1                  # de DTD uit de kop wordt nooit opgehaald


# ------------------------------------------------------------------ T §4.1: interne links
@pytest.mark.parametrize(("naam", "bestand"), [("rss", "xml/interne_link.xml"), ("torznab", "xml/interne_link.xml"),
                                               ("http_xml", "xml/interne_link.xml"),
                                               ("http_json", "json/interne_link.json"),
                                               ("html", "html/interne_link.html")])
def test_interne_links_worden_nooit_opgehaald(naam: str, bestand: str) -> None:
    assert MANIFEST[bestand]["verwacht"] == "blocked_by_policy"
    adapter = adapter_for(naam)
    releases = adapter.parse(raw(vector(bestand)))
    assert releases and all(not (r.download_url or "").startswith("file:") for r in releases)
    ctx, requests = make_ctx(lambda request: reply(nz.torrent_bytes("x", "Mock")), access_class="K1")
    for r in releases:
        assert status_of(lambda r=r: adapter.resolve_download(ctx, r)) == "blocked_by_policy"
    assert requests == []                          # niet één verzoek naar binnen
    assert ctx.breakers.snapshot() == {} or all(s["state"] == "closed" for s in ctx.breakers.snapshot().values())


def test_xss_in_titel_en_link_blijft_tekst() -> None:
    assert adapter_for("html").parse(raw(vector("html/xss_titel.html"))) == []  # javascript: is geen doel
    veilig = vector("html/xss_titel.html").replace(b"javascript:alert(1)", b"/dl/1.torrent")
    (r,) = adapter_for("html").parse(raw(veilig))
    assert r.title == "Mock.Release" and "alert" not in r.title and r.download_url == "/dl/1.torrent"
    reeksen = json.loads(vector("json/sqli_reeksen.json"))["reeksen"]  # T §4.12: aanvalsreeksen blijven tekst
    body = json.dumps({"results": [{"title": t, "guid": t, "link": "/dl/1"} for t in reeksen]})
    assert [r.title for r in adapter_for("http_json").parse(raw(body))] == reeksen and len(reeksen) > 5


# ------------------------------------------------------------------ T §4.7: malafide bestanden
@pytest.mark.parametrize("bestand", by("torrent", "geweigerd") + by("nzb", "geweigerd"))
def test_ongeldige_en_malafide_bestanden_worden_geweigerd(bestand: str) -> None:
    protocol = "usenet" if bestand.startswith("nzb/") else "torrent"
    adapter = adapter_for("newznab" if protocol == "usenet" else "torznab")
    body = vector(bestand)
    ctx, requests = make_ctx(lambda request: reply(body, content_type="application/octet-stream"))
    with pytest.raises(EngineError) as caught:
        adapter.resolve_download(ctx, release(protocol, f"{BASE}/get/1"))
    assert caught.value.status in ("parse_error", "blocked_by_policy") and len(requests) == 1
    assert ".exe" not in str(caught.value) and "leesmij" not in str(caught.value)  # geen stuk van het bestand
    assert caught.value.reasons                     # de redenen zijn er wel voor de audit
    assert ctx.breakers.snapshot()["direct:demo"]["state"] == "closed"  # een weigering is geen storing


def test_goede_bestanden_komen_door_en_verkeerde_soort_niet() -> None:
    torrent, nzb = nz.torrent_bytes("m", "Mock.Film.2024.1080p.WEB-DL-MOCK"), nz.nzb_bytes(
        "m", "Mock.Film.2024.1080p.WEB-DL-MOCK", [("Mock.Film.2024.1080p.WEB-DL-MOCK.mkv", 1000)])
    ctx, _ = make_ctx(lambda request: reply(nzb if "nzb" in request.url.path else torrent))
    assert adapter_for("torznab").resolve_download(ctx, release("torrent", f"{BASE}/t")).body == torrent
    assert adapter_for("newznab").resolve_download(ctx, release("usenet", f"{BASE}/nzb")).body == nzb
    assert status_of(lambda: adapter_for("newznab").resolve_download(ctx, release("usenet", f"{BASE}/t"))) \
        == "parse_error"
    assert status_of(lambda: adapter_for("torznab").resolve_download(ctx, release("torrent", f"{BASE}/nzb"))) \
        == "parse_error"
    for doel in ("javascript:alert(1)", "file:///etc/passwd", None):
        assert status_of(lambda doel=doel: adapter_for("torznab").resolve_download(
            ctx, release("torrent", doel))) == "blocked_by_policy"
    kwaad = "magnet:?xt=urn:btih:" + "d" * 40 + "&dn=Mock.Film.2024.1080p.mkv.exe"
    assert status_of(lambda: adapter_for("torznab").resolve_download(
        ctx, release("torrent", None, extra={"magnet": kwaad}))) == "blocked_by_policy"
    assert status_of(lambda: adapter_for("torznab").resolve_download(
        ctx, release("torrent", None, extra={"magnet": "magnet:?xt=urn:btih:kapot"}))) == "parse_error"


# ------------------------------------------------------------------ kwaadaardige simulator
@pytest.fixture
def lab_app() -> Any:
    return lab.create_app(apikey=KEY, ander_adres="https://ander.testlab.invalid", timeout_s=0.01,
                          max_stroom_mib=12)


@pytest.mark.parametrize(("soort", "verwacht"), [
    ("auth", {"auth_error"}), ("429", {"rate_limited"}), ("quota", {"quota_exhausted"}),
    ("challenge", {"challenge_required"}), ("misvormd", {"parse_error"}), ("500", FAILURE_STATUSES),
    ("503", {"unavailable"}),
])
def test_storingen_van_de_simulator_krijgen_de_juiste_klasse(lab_app: Any, soort: str, verwacht: set[str]) -> None:
    ctx, _ = make_ctx(via(lab_app), options={"api_path": f"/storing/{soort}"})
    adapter = adapter_for("torznab")
    with pytest.raises(EngineError) as caught:
        adapter.parse(adapter.search(ctx, C.SearchQuery(q="mock")))
    assert caught.value.status in verwacht and KEY not in str(caught.value)
    if soort in ("429", "quota"):
        assert caught.value.error.retry_after_s == (7 if soort == "429" else 86400)
        assert status_of(lambda: adapter.search(ctx, C.SearchQuery(q="mock"))) in ("rate_limited", "breaker_open",
                                                                                   "backoff")
        assert lab_app.state.tellers[f"/storing/{soort}"] == 1  # geen herhaling, de straf geldt lokaal
    else:
        assert lab_app.state.tellers[f"/storing/{soort}"] == 1  # een adapter herhaalt nooit


def test_lege_bron_is_leeg_en_geen_fout(lab_app: Any) -> None:
    ctx, _ = make_ctx(via(lab_app), options={"api_path": "/storing/leeg"})
    adapter = adapter_for("torznab")
    assert adapter.parse(adapter.search(ctx, C.SearchQuery(q="mock"))) == []


def test_defecte_bron_blokkeert_andere_indexers_niet(lab_app: Any) -> None:
    limiter, breakers = IndexerLimiter(), Breakers()
    transport = via(lab_app)
    kapot, _ = make_ctx(transport, slug="kapot", options={"api_path": "/storing/503"}, limiter=limiter,
                        breakers=breakers, secrets={"api_key": KEY})
    kwaad, _ = make_ctx(transport, slug="kwaad", options={"api_path": "/vector/xml/miljard_lach.xml"},
                        limiter=limiter, breakers=breakers, secrets={"api_key": KEY})
    goed, _ = make_ctx(transport, slug="goed", options={"api_path": "/kring/api"}, limiter=limiter,
                       breakers=breakers, secrets={"api_key": KEY})
    adapter = adapter_for("torznab")
    uitslagen = [status_of(lambda: adapter.search(kapot, C.SearchQuery(q="mock"))) for _ in range(8)]
    assert uitslagen == ["unavailable"] * 5 + ["breaker_open"] * 3
    assert lab_app.state.tellers["/storing/503"] == 5          # daarna wordt de bron met rust gelaten
    for _ in range(3):
        assert status_of(lambda: adapter.parse(adapter.search(kwaad, C.SearchQuery(q="mock")))) == "parse_error"
    for _ in range(3):                                         # de gezonde indexer merkt er niets van
        assert len(adapter.parse(adapter.search(goed, C.SearchQuery(q="mock")))) == 2
    states = {source: s["state"] for source, s in breakers.snapshot().items()}
    assert states["direct:kapot"] == "open" and states["direct:goed"] == "closed"
    assert states.get("direct:kwaad", "closed") == "closed"


@pytest.mark.parametrize("doel", ["metadata", "linklocal", "linklocal_v6", "loopback", "prive", "v4_in_v6",
                                  "decimaal", "bestand"])
def test_doorverwijzing_bij_downloadresolutie_naar_binnen_wordt_geweigerd(lab_app: Any, doel: str) -> None:
    ctx, _ = make_ctx(via(lab_app))
    with pytest.raises(EngineError) as caught:
        adapter_for("torznab").resolve_download(ctx, release("torrent", f"{BASE}/redirect/doel/{doel}"))
    assert caught.value.status in ("blocked_by_policy", "error")
    assert sum(lab_app.state.tellers.values()) == 1            # alleen het eerste verzoek, niets naar binnen


def test_doorverwijzing_naar_andere_host_magnet_keten_en_te_groot(lab_app: Any) -> None:
    adapter = adapter_for("torznab")
    ctx, _ = make_ctx(via(lab_app))
    fetched = adapter.resolve_download(ctx, release("torrent", f"{BASE}/redirect/anderehost"))
    assert fetched.kind == "torrent" and lab_app.state.lekken == [
        {"apikey_in_query": False, "authorization": False, "x-api-key": False, "cookie": False}]
    koekje, _ = make_ctx(via(lab_app), options={"auth": "cookie_door_gebruiker"}, secrets={"cookie": "uid=7"})
    adapter.resolve_download(koekje, release("torrent", f"{BASE}/redirect/anderehost"))
    assert lab_app.state.lekken[-1]["cookie"] is False         # het cookie van A gaat niet naar B (T §4.8)

    magnet = adapter.resolve_download(ctx, release("torrent", f"{BASE}/redirect/doel/magnet"))
    assert magnet.kind == "magnet" and magnet.magnet == lab.DOELEN["magnet"]
    assert adapter.resolve_download(ctx, release("torrent", f"{BASE}/redirect/keten/3")).kind == "torrent"
    for pad in ("/redirect/keten/4", "/redirect/kring/a"):
        assert status_of(lambda pad=pad: adapter.resolve_download(ctx, release("torrent", BASE + pad))) == "error"
    assert status_of(lambda: adapter.resolve_download(
        ctx, release("torrent", f"{BASE}/stroom/te_groot?mib=11&soort=torrent"))) == "too_large"


def test_sleutel_gaat_niet_mee_naar_een_downloadlink_op_een_andere_host() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply(nz.torrent_bytes("m", "Mock.Film.2024.1080p.WEB-DL-MOCK"))

    for options, secrets in (({}, {"api_key": KEY}), ({"auth": "header"}, {"header": KEY}),
                             ({"auth": "cookie_door_gebruiker"}, {"cookie": f"sessie={KEY}"})):
        ctx, _ = make_ctx(handler, options=options, secrets=secrets)
        for url in ("https://elders.example/dl/1", "http://indexer.example/dl/1", f"{BASE}:8443/dl/1"):
            adapter_for("torznab").resolve_download(ctx, release("torrent", url))
            assert KEY not in str(seen[-1].url) + str(dict(seen[-1].headers)), url
        adapter_for("torznab").resolve_download(ctx, release("torrent", f"{BASE}/dl/1"))
        assert KEY in str(seen[-1].url) + str(dict(seen[-1].headers))  # wel naar de eigen oorsprong
