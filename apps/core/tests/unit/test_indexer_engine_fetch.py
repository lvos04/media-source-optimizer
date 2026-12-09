"""Ophaallaag van de indexer-engine: dreigingsmodel 4.1 (SSRF), 4.2 (rebinding), 4.3 (doorverwijzingen),
4.4 (XXE), 4.5 (bommen), 4.8 (geheimen), 4.9 (redactie) en de grootte- en tijdgrenzen. Geen netwerk, geen
database: de naamsopvraag en het transport zijn testdubbels."""

from __future__ import annotations

import gzip
import zlib

import httpx
import pytest

from mso.features.indexer_engine import fetch as F
from mso.features.indexer_engine.errors import EngineError
from mso.security import BodyTooLarge, UnsafeTarget, read_bounded, resolve_pinned

PUBLIC = "93.184.216.34"
SECRET = "s3cr3t-Sleutel-0123456789"


def public(host: str, port: int) -> list[str]:
    return [PUBLIC]


def reply(status: int, content=b"", headers: dict[str, str] | None = None) -> httpx.Response:
    """Gestreamd antwoord, zoals van een echte verbinding (httpx leest ``content=bytes`` anders zelf al in)."""
    return httpx.Response(status, headers=headers, content=iter([content]) if isinstance(content, bytes) else content)


class Server:
    """Transportdubbel: legt elk verzoek vast en antwoordt via ``handler``."""

    def __init__(self, handler=None) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler or (lambda request: reply(200, content=b"ok"))
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def get(url: str, server: Server, **kw):
    kw.setdefault("resolver", public)
    return F.fetch(url, transport=server.transport, **kw)


def refused(url: str, status: str = "blocked_by_policy", **kw) -> EngineError:
    server = Server()
    with pytest.raises(EngineError) as caught:
        get(url, server, **kw)
    assert caught.value.status == status
    assert server.requests == [], "er mag geen verbinding zijn gemaakt"
    return caught.value


# ------------------------------------------------------------------ 4.1 SSRF
@pytest.mark.parametrize("host", [
    "10.0.0.5", "172.16.3.4", "192.168.1.10", "100.64.0.1",      # privé en gedeelde adresruimte
    "127.0.0.1", "169.254.169.254", "0.0.0.0",                   # loopback, metagegevens, onbepaald
    "[::1]", "[fe80::1]", "[fd12:3456::1]", "[fd00:ec2::254]",   # IPv6: loopback, link-local, uniek lokaal
    "[::ffff:10.0.0.5]", "[::ffff:169.254.169.254]", "[::ffff:127.0.0.1]",  # IPv4-in-IPv6
    "[64:ff9b::a00:5]",                                          # NAT64 naar 10.0.0.5
])
def test_catalogusbron_naar_intern_adres_wordt_geweigerd_zonder_verbinding(host: str) -> None:
    refused(f"https://{host}/api", resolver=None)


@pytest.mark.parametrize("host", ["2130706433", "0177.0.0.1", "0x7f.0.0.1"])
def test_decimale_octale_en_hexadecimale_schrijfwijze_bereikt_loopback_niet(host: str) -> None:
    """De systeemopvraag leest deze vormen als 127.0.0.1 (geweigerd) of kent ze niet (onbereikbaar)."""
    server = Server()
    with pytest.raises(EngineError) as caught:
        F.fetch(f"https://{host}/api", transport=server.transport)
    assert caught.value.status in ("blocked_by_policy", "unavailable") and server.requests == []


@pytest.mark.parametrize("answer", ["10.1.2.3", "127.0.0.1", "169.254.169.254", "::1", "fd00::1", "::ffff:192.168.0.1"])
def test_naam_die_naar_intern_adres_wijst_wordt_geweigerd(answer: str) -> None:
    refused("https://indexer.example/api", resolver=lambda h, p: [answer])


def test_alleen_http_en_https_en_geen_inloggegevens_in_het_adres() -> None:
    refused("ftp://indexer.example/x")
    refused("file:///etc/passwd")
    err = refused(f"https://gebruiker:{SECRET}@indexer.example/x")
    assert SECRET not in str(err)


def test_catalogusbron_alleen_op_vaste_poorten() -> None:
    refused("https://indexer.example:6379/")
    assert get("https://indexer.example:8443/", Server()).status == 200


def test_k7_mag_naar_lan_maar_nooit_naar_metagegevens() -> None:
    server = Server()
    lan = F.FetchPolicy(public_only=False)
    assert get("http://spotweb.lan:8085/api", server, policy=lan, resolver=lambda h, p: ["192.168.1.20"]).status == 200
    assert server.requests[0].url.host == "192.168.1.20"
    refused("http://spotweb.lan/api", policy=lan, resolver=lambda h, p: ["169.254.169.254"])


def test_definitie_alleen_naar_gedeclareerde_hosts() -> None:
    policy = F.FetchPolicy(allowed_hosts=frozenset({"indexer.example"}))
    assert get("https://indexer.example/a", Server(), policy=policy).status == 200
    refused("https://elders.example/a", policy=policy)


# ------------------------------------------------------------------ 4.2 DNS-rebinding
def test_verbinding_gaat_naar_het_gecontroleerde_adres_met_de_naam_voor_tls_en_host() -> None:
    answers = iter([[PUBLIC], ["10.0.0.5"]])  # eerst publiek, bij een tweede opvraag intern
    calls = []

    def rebinding(host: str, port: int) -> list[str]:
        calls.append(host)
        return next(answers)

    server = Server()
    assert get("https://indexer.example/api?t=caps", server, resolver=rebinding).status == 200
    [request] = server.requests
    assert calls == ["indexer.example"], "precies één naamsopvraag per verbinding"
    assert request.url.host == PUBLIC and request.url.path == "/api" and request.url.params["t"] == "caps"
    assert request.headers["host"] == "indexer.example"
    assert request.extensions["sni_hostname"] == "indexer.example"
    # De volgende verbinding vraagt opnieuw op en wordt nu geweigerd.
    refused("https://indexer.example/api", resolver=rebinding)


def test_gemengd_antwoord_met_een_intern_adres_wordt_geweigerd() -> None:
    refused("https://indexer.example/", resolver=lambda h, p: [PUBLIC, "10.0.0.5"])
    with pytest.raises(UnsafeTarget):
        resolve_pinned("https://indexer.example/", public_only=True, resolver=lambda h, p: ["192.168.0.2", PUBLIC])


def test_naam_zonder_adres_is_onbereikbaar_en_ipv6_wordt_vastgepind() -> None:
    refused("https://indexer.example/", "unavailable", resolver=lambda h, p: [])
    server = Server()
    get("https://indexer.example/x", server, resolver=lambda h, p: ["2606:2800:220:1:248:1893:25c8:1946"])
    assert server.requests[0].url.host == "2606:2800:220:1:248:1893:25c8:1946"
    assert server.requests[0].headers["host"] == "indexer.example"


# ------------------------------------------------------------------ 4.3 doorverwijzingen
def redirecting(table: dict[str, str]):
    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.headers['host']}{request.url.path}"
        if key in table:
            return reply(302, headers={"location": table[key]})
        return reply(200, content=b"bestand")
    return handler


def test_doorverwijzing_wordt_standaard_niet_gevolgd() -> None:
    server = Server(redirecting({"indexer.example/a": "https://indexer.example/b"}))
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/a", server)
    assert caught.value.status == "error" and len(server.requests) == 1


def test_keten_van_vier_wordt_afgebroken_en_drie_mag() -> None:
    chain = {f"indexer.example/{i}": f"/{i + 1}" for i in range(4)}
    follow = F.FetchPolicy(max_redirects=3)
    server = Server(redirecting(chain))
    with pytest.raises(EngineError):
        get("https://indexer.example/0", server, policy=follow)
    assert len(server.requests) == 4
    result = get("https://indexer.example/1", Server(redirecting(chain)), policy=follow)
    assert result.status == 200 and result.hops == 3
    # Een adapter kan nooit meer dan drie stappen declareren.
    many = {f"indexer.example/{i}": f"/{i + 1}" for i in range(10)}
    server = Server(redirecting(many))
    with pytest.raises(EngineError):
        get("https://indexer.example/0", server, policy=F.FetchPolicy(max_redirects=99))
    assert len(server.requests) == 4


def test_kring_wordt_afgebroken() -> None:
    server = Server(redirecting({"indexer.example/a": "/b", "indexer.example/b": "/a"}))
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/a", server, policy=F.FetchPolicy(max_redirects=3))
    assert "kring" in str(caught.value) and len(server.requests) == 2


def test_doel_intern_en_lager_schema_worden_geweigerd() -> None:
    follow = F.FetchPolicy(max_redirects=3)
    resolver = lambda h, p: ["10.0.0.9"] if h == "intern.example" else [PUBLIC]  # noqa: E731
    server = Server(redirecting({"indexer.example/a": "https://intern.example/admin"}))
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/a", server, policy=follow, resolver=resolver)
    assert caught.value.status == "blocked_by_policy" and len(server.requests) == 1
    for target in ("http://169.254.169.254/latest/meta-data", "http://indexer.example/b", "file:///etc/passwd"):
        server = Server(redirecting({"indexer.example/a": target}))
        with pytest.raises(EngineError) as caught:
            get("https://indexer.example/a", server, policy=follow)
        assert caught.value.status == "blocked_by_policy" and len(server.requests) == 1, target


def test_geheimen_gaan_niet_mee_naar_een_andere_host() -> None:
    secrets = F.Secrets(params={"apikey": SECRET}, headers={"X-Api-Key": SECRET}, cookies={"uid": SECRET})
    server = Server(redirecting({"indexer.example/get": "https://cdn.example/bestand.nzb"}))
    result = get("https://indexer.example/get", server, policy=F.FetchPolicy(max_redirects=1), secrets=secrets,
                 headers={"Cookie": "van-de-aanroeper=1", "Accept": "application/x-nzb"})
    first, second = server.requests
    assert result.status == 200 and result.origin == "https://cdn.example"
    assert first.url.params["apikey"] == SECRET and first.headers["x-api-key"] == SECRET
    assert first.headers["cookie"] == f"uid={SECRET}"
    assert second.headers["host"] == "cdn.example" and second.headers["accept"] == "application/x-nzb"
    sent = str(second.url) + repr(sorted(second.headers.items()))
    assert SECRET not in sent and "cookie" not in second.headers and "x-api-key" not in second.headers
    # Ook een andere poort of een ander schema op dezelfde host is een andere oorsprong.
    server = Server(redirecting({"indexer.example/get": "https://indexer.example:8443/x"}))
    get("https://indexer.example/get", server, policy=F.FetchPolicy(max_redirects=1), secrets=secrets)
    assert SECRET not in str(server.requests[1].url) + repr(sorted(server.requests[1].headers.items()))


def test_magnet_als_doel_is_een_gegeven_en_wordt_niet_gevolgd() -> None:
    magnet = "magnet:?xt=urn:btih:" + "a" * 40
    server = Server(redirecting({"indexer.example/dl": magnet}))
    result = get("https://indexer.example/dl", server, policy=F.FetchPolicy(max_redirects=3))
    assert result.magnet == magnet and len(server.requests) == 1


def test_vaste_koppen_en_geen_kringkop() -> None:
    server = Server()
    get("https://indexer.example/", server, headers={"Accept-Encoding": "br", "Host": "kwaad.example"})
    headers = server.requests[0].headers
    assert headers["user-agent"].startswith("MediaSourceOptimizer/")
    assert headers["accept-encoding"] == "gzip, deflate" and headers["host"] == "indexer.example"
    assert "x-mso-trace" not in headers and "cookie" not in headers


# ------------------------------------------------------------------ 4.5 bommen en grenzen
def test_gzip_bom_wordt_afgebroken_op_de_grens_na_decompressie() -> None:
    bomb = gzip.compress(b"\0" * (64 * F.MIB))  # ongeveer 64 KiB over de lijn, 64 MiB uitgepakt
    assert len(bomb) < F.MIB
    server = Server(lambda r: reply(200, content=bomb, headers={"content-encoding": "gzip"}))
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/", server)
    assert caught.value.status == "too_large"


def test_begrensd_lezen_pakt_nooit_meer_uit_dan_de_grens() -> None:
    bomb = zlib.compress(b"\0" * (32 * F.MIB))
    with pytest.raises(BodyTooLarge):
        read_bounded(iter([bomb]), 1024, "deflate")
    assert read_bounded(iter([gzip.compress(b"abc" * 100)]), 300, "gzip") == b"abc" * 100
    assert read_bounded(iter([b"ab", b"cd"]), 4) == b"abcd"
    with pytest.raises(BodyTooLarge):
        read_bounded(iter([b"ab", b"cde"]), 4)
    for encoding, data in (("br", b"x"), ("gzip", b"geen gzip"), ("gzip, gzip", b"x")):
        with pytest.raises(ValueError):
            read_bounded(iter([data]), 1024, encoding)


def test_oneindige_stroom_stopt_op_de_grootte_of_de_tijdgrens() -> None:
    def endless():
        while True:
            yield b"x" * 65536

    server = Server(lambda r: reply(200, content=endless()))
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/", server)
    assert caught.value.status == "too_large"
    ticks = iter(range(0, 10_000, 20))  # elke blik op de klok is 20 s later
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/", Server(lambda r: reply(200, content=endless())),
            clock=lambda: next(ticks))
    assert caught.value.status == "timeout"


def test_grens_per_soort_en_te_groot_volgens_de_kop() -> None:
    assert F.LIMITS == {"search": 8 * F.MIB, "nzb": 16 * F.MIB, "torrent": 10 * F.MIB}
    nine = b"x" * (9 * F.MIB)
    assert len(get("https://indexer.example/", Server(lambda r: reply(200, content=nine)), kind="nzb").body) \
        == 9 * F.MIB
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/", Server(lambda r: reply(200, content=nine)))
    assert caught.value.status == "too_large"


def test_niet_ondersteunde_codering_en_transportfouten_krijgen_een_klasse() -> None:
    server = Server(lambda r: reply(200, content=b"x", headers={"content-encoding": "br"}))
    with pytest.raises(EngineError) as caught:
        get("https://indexer.example/", server)
    assert caught.value.status == "parse_error"

    def boom(exc: Exception):
        def handler(request: httpx.Request) -> httpx.Response:
            raise exc
        return handler

    for exc, status in ((httpx.ConnectTimeout("t"), "timeout"), (httpx.ReadTimeout("t"), "timeout"),
                        (httpx.ConnectError("c"), "unavailable")):
        server = Server(boom(exc))
        with pytest.raises(EngineError) as caught:
            get("https://indexer.example/", server)
        assert caught.value.status == status and len(server.requests) == 1, "de ophaallaag herhaalt nooit"


def test_challenge_wordt_herkend_en_niet_opgelost() -> None:
    page = b"<html><div class='g-recaptcha'>Bewijs dat je een mens bent</div></html>"
    server = Server(lambda r: reply(403, content=page))
    assert get("https://indexer.example/", server).challenge is True
    server = Server(lambda r: reply(503, headers={"cf-mitigated": "challenge"}))
    assert get("https://indexer.example/", server).challenge is True
    assert get("https://indexer.example/", Server(lambda r: reply(403, content=b"nee"))).challenge is False
    assert len(server.requests) == 1


# ------------------------------------------------------------------ 4.4 XXE en 4.5 XML/JSON
XXE = [
    b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r>&x;</r>',
    b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "http://169.254.169.254/">]><r>&x;</r>',
    b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY % p SYSTEM "http://kwaad.example/x.dtd"> %p;]><r/>',
    b'<?xml version="1.0"?><!DOCTYPE r SYSTEM "http://kwaad.example/x.dtd"><r/>',
    b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">'
    b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;">]><l>&c;</l>',
    b"<r><open>", b"", b"geen xml",
]


@pytest.mark.parametrize("body", XXE)
def test_xml_met_dtd_entiteit_of_fout_is_parse_error(body: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def no_network(*a, **kw):
        raise AssertionError("de XML-ingang mag geen verbinding maken")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    with pytest.raises(EngineError) as caught:
        F.parse_xml(body)
    assert caught.value.status == "parse_error"
    assert "root:" not in str(caught.value) and "passwd" not in str(caught.value)


def test_xml_grens_op_diepte_en_knopen_en_gewone_feed_werkt() -> None:
    root = F.parse_xml(b'<rss><channel><item><title>A &amp; B</title></item></channel></rss>')
    assert root.tag == "rss" and root.find("channel/item/title").text == "A & B"
    deep = b"<a>" * 5000 + b"</a>" * 5000
    wide = b"<r>" + b"<i/>" * 1000 + b"</r>"
    for body, kw in ((deep, {}), (wide, {"max_nodes": 500})):
        with pytest.raises(EngineError) as caught:
            F.parse_xml(body, **kw)
        assert caught.value.status == "parse_error"
    assert len(F.parse_xml(wide)) == 1000


def test_json_grens_op_diepte() -> None:
    assert F.parse_json(b'{"a": [1, {"b": "]]]]{{{{ \\" [[["}]}') == {"a": [1, {"b": ']]]]{{{{ " [[['}]}
    for body in (b"[" * 100_000 + b"]" * 100_000, b'{"a":' * 65 + b"1" + b"}" * 65, b"{", b""):
        with pytest.raises(EngineError) as caught:
            F.parse_json(body)
        assert caught.value.status == "parse_error"


# ------------------------------------------------------------------ 4.8 en 4.9 geheimen en redactie
def test_fouten_noemen_alleen_schema_en_host() -> None:
    secrets = F.Secrets(params={"apikey": SECRET})
    url = f"https://indexer.example/pad/{SECRET}/rss?passkey={SECRET}"
    for handler in (lambda r: reply(200, content=b"x" * (9 * F.MIB)),
                    lambda r: reply(302, headers={"location": f"/verder?rsskey={SECRET}"})):
        with pytest.raises(EngineError) as caught:
            get(url, Server(handler), secrets=secrets)
        text = f"{caught.value} {caught.value.error.message} {caught.value.__cause__} {caught.value.__context__}"
        assert SECRET not in text and "/pad/" not in text and "indexer.example" in text
    assert SECRET not in repr(secrets) and F.safe_origin(url) == "https://indexer.example"


def test_scrub_haalt_letterlijke_geheimen_weg_ook_zonder_patroon() -> None:
    cookie, key = "kL9-cookiewaarde", "pad-sleutel-zonder-naam"
    text = f"fout bij /rss/{key}/feed met {cookie} en apikey=abc123 en authkey {key}"
    out = F.scrub(text, [key, cookie, ""])
    assert key not in out and cookie not in out and "abc123" not in out
    assert F.scrub("niets geheims") == "niets geheims"
