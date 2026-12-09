"""Adaptercontract, resultaatmodel, foutklassen, de context (``ctx.fetch``) en de gezondheidscontrole."""

from __future__ import annotations

import inspect
import socket

import httpx
import pytest

from mso.domain.release import NormalizedRelease, dedupe
from mso.features.indexer_engine import contract as C
from mso.features.indexer_engine import health
from mso.features.indexer_engine.breaker import Breakers
from mso.features.indexer_engine.errors import (
    FAILURE_STATUSES,
    OWNER_STATUSES,
    STATUSES,
    EngineError,
    SourceError,
    classify,
    retry_after,
)
from mso.features.indexer_engine.fetch import parse_xml
from mso.features.indexer_engine.ratelimit import IndexerLimiter, RateSpec
from mso.security import BodyTooLarge, UnsafeTarget

SECRET = "kluis-Sleutel-9876543210"
FEED = (b'<rss><channel><item><title>Voorbeeld.S01E01.1080p</title><guid>g-1</guid>'
        b'<category>5040</category><category>Anime/Raar</category></item></channel></rss>')


class Demo(C.Adapter):
    name = "demo"

    def config_schema(self) -> C.ConfigSchema:
        return C.ConfigSchema((C.ConfigField("api_path", default="/api"), C.ConfigField("limiet", "int"),
                               C.ConfigField("anime", "bool", required=True)))

    def auth_spec(self) -> C.AuthSpec:
        return C.AuthSpec("api_key", ("api_key",), "query", "apikey")

    def capabilities(self, ctx: C.AdapterContext) -> C.Capabilities:
        return C.Capabilities(("search", "tvsearch"), ("tvdbid",), (5000, 5040), rss=True)

    def health(self, ctx: C.AdapterContext) -> C.HealthResult:
        ctx.fetch(ctx.config.url + "/api", params={"t": "caps"}, auth=self.authenticate(ctx))
        return C.HealthResult("ok")

    def search(self, ctx: C.AdapterContext, query: C.SearchQuery) -> C.RawPage:
        result = ctx.fetch(ctx.config.url + "/api", params={"t": query.kind, "q": query.q},
                           auth=self.authenticate(ctx))
        return C.RawPage(ctx.source_id, result.body, result.content_type, result.status)

    def parse(self, raw: C.RawPage) -> list[NormalizedRelease]:
        out: list[NormalizedRelease] = []
        for item in parse_xml(raw.body).iter("item"):
            native = [c.text or "" for c in item.findall("category")]
            out.append(C.EngineRelease(
                protocol="usenet", source_id=raw.source_id, origin="direct", title=item.findtext("title") or "",
                guid=item.findtext("guid") or "", categories=self.map_categories(native), adapter=self.name,
                native_categories=native, access_class="K2", download_kind="nzb", match_basis="titel"))
        return out

    def resolve_download(self, ctx: C.AdapterContext, release: NormalizedRelease) -> C.Fetched:
        result = ctx.fetch(release.download_url or "", kind="nzb", auth=self.authenticate(ctx), max_redirects=3)
        return C.Fetched("nzb", result.body, content_type=result.content_type)


def make_ctx(handler, *, access_class: str = "K2", limits: RateSpec | None = None, secret: str | None = SECRET):
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    ctx = C.AdapterContext(
        "direct:demo", C.IndexerConfig("demo", "https://indexer.example"), access_class=access_class,
        limits=limits or RateSpec(), limiter=IndexerLimiter(), breakers=Breakers(),
        secret_source=lambda name: secret if name == "indexer.demo.api_key" else None,
        fetch_options={"transport": httpx.MockTransport(handle), "resolver": lambda h, p: ["93.184.216.34"]})
    return ctx, requests


def reply(status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, headers=headers, content=iter([body]))


# ------------------------------------------------------------------ contract
def test_de_elf_onderdelen_met_de_afgesproken_handtekeningen() -> None:
    expected = {
        "config_schema": ["self"], "validate": ["self", "cfg"],
        "auth_spec": ["self"], "authenticate": ["self", "ctx"],
        "capabilities": ["self", "ctx"], "health": ["self", "ctx"],
        "search": ["self", "ctx", "query"], "rss": ["self", "ctx", "cats", "limit"],
        "parse": ["self", "raw"], "map_categories": ["self", "native"],
        "resolve_download": ["self", "ctx", "release"], "limits": ["self"],
        "classify": ["self", "exc_or_response"],
    }
    for name, params in expected.items():
        assert list(inspect.signature(getattr(C.Adapter, name)).parameters) == params, name
    with pytest.raises(TypeError):
        C.Adapter()  # type: ignore[abstract]
    assert C.AUTH_KINDS == ("none", "api_key", "header", "cookie_door_gebruiker", "login_formulier")
    assert isinstance(Demo().limits(), RateSpec)


def test_foutklassen_bestaand_plus_nieuw() -> None:
    assert STATUSES == (
        "ok", "empty", "timeout", "error", "category_error", "skipped_cycle", "skipped_scope", "rate_limited",
        "backoff", "auth_error", "unavailable",
        "quota_exhausted", "breaker_open", "parse_error", "definition_limit", "blocked_by_policy",
        "challenge_required", "too_large")
    assert FAILURE_STATUSES == {"timeout", "error", "unavailable"}
    assert OWNER_STATUSES == {"auth_error", "quota_exhausted", "challenge_required"}
    with pytest.raises(ValueError):
        SourceError("verzonnen")


def test_config_onbekend_veld_is_weigering_en_geen_geheim_in_de_configuratie() -> None:
    cfg = Demo().validate({"slug": "demo", "url": "https://indexer.example/", "anime": True})
    assert cfg == C.IndexerConfig("demo", "https://indexer.example", {"api_path": "/api", "limiet": None,
                                                                      "anime": True})
    for bad in ({"anime": True, "vreemd": 1}, {}, {"anime": "ja"}, {"anime": True, "limiet": "10"},
                {"anime": True, "limiet": True}):
        with pytest.raises(ValueError):
            Demo().validate({"slug": "demo", "url": "https://indexer.example", **bad})
    with pytest.raises(ValueError):
        Demo().validate({"url": "https://indexer.example", "anime": True})
    for name in ("api_key", "apikey", "cookie", "password", "passkey", "token"):
        with pytest.raises(ValueError):
            C.ConfigSchema((C.ConfigField(name),))


def test_parse_is_zuiver_en_levert_het_genormaliseerde_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*a, **kw):
        raise AssertionError("parse mag geen netwerk gebruiken")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    raw = C.RawPage("direct:demo", FEED, "application/rss+xml")
    first, second = Demo().parse(raw), Demo().parse(raw)
    assert first == second and len(first) == 1, "zelfde invoer, zelfde uitvoer"
    release = first[0]
    assert isinstance(release, NormalizedRelease) and release.source_id == "direct:demo"
    assert release.categories == [5040, 8000] and release.native_categories == ["5040", "Anime/Raar"]
    assert (release.adapter, release.access_class, release.download_kind, release.match_basis) == \
        ("demo", "K2", "nzb", "titel")
    assert release.as_dict()["freshness_s"] is None and release.definition_version == ""
    assert len(dedupe(first + second)) == 1, "bestaande ontdubbeling werkt op het uitgebreide model"


def test_resultaatmodel_voegt_alleen_toe_en_weigert_onbekende_waarden() -> None:
    base = {"protocol": "torrent", "source_id": "s", "origin": "direct", "title": "t", "guid": "g"}
    assert C.EngineRelease(**base).access_class == "K8", "bij twijfel de strengste"
    added = set(C.EngineRelease.__dataclass_fields__) - set(NormalizedRelease.__dataclass_fields__)
    assert added == {"adapter", "definition_version", "native_categories", "access_class", "download_kind",
                     "match_basis", "freshness_s"}
    for bad in ({"access_class": "K9"}, {"download_kind": "exe"}, {"match_basis": "gok"}):
        with pytest.raises(ValueError):
            C.EngineRelease(**base, **bad)


def test_categorietoewijzing_onbekend_wordt_other() -> None:
    assert Demo().map_categories(["2000", "5070", "Films", "", "99999", "0", "²000", "5070", "9" * 5000]) == \
        [2000, 5070, 8000]


def test_adapterregister_weigert_dubbele_en_lege_namen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(C, "ADAPTERS", {})
    assert C.register_adapter(Demo) is Demo and C.register_adapter(Demo) is Demo and C.ADAPTERS == {"demo": Demo}

    class Other(Demo):
        pass

    class Nameless(Demo):
        name = ""

    for cls in (Other, Nameless):
        with pytest.raises(ValueError):
            C.register_adapter(cls)


# ------------------------------------------------------------------ foutindeling
def test_standaardindeling_van_fouten_en_antwoorden() -> None:
    class R:
        def __init__(self, status: int, headers: dict | None = None, challenge: bool = False) -> None:
            self.status, self.headers, self.challenge = status, headers or {}, challenge

    cases = [
        (R(200), "ok"), (R(204), "ok"), (R(401), "auth_error"), (R(403), "auth_error"),
        (R(403, challenge=True), "challenge_required"), (R(429), "rate_limited"), (R(408), "timeout"),
        (R(504), "timeout"), (R(500), "unavailable"), (R(503), "unavailable"), (R(404), "error"),
        (httpx.ReadTimeout("x"), "timeout"), (httpx.ConnectError("x"), "unavailable"),
        (UnsafeTarget("x"), "blocked_by_policy"), (UnsafeTarget("x", "dns_failure"), "unavailable"),
        (BodyTooLarge("x"), "too_large"), (EngineError("parse_error"), "parse_error"),
        (RuntimeError(f"lek {SECRET}"), "error"), (object(), "error"),
    ]
    for value, status in cases:
        err = classify(value)
        assert err.status == status and SECRET not in err.message, value
    assert classify(R(429, {"retry-after": "120"})).retry_after_s == 120
    assert retry_after({"retry-after": "99999999"}) == 86400 and retry_after({"retry-after": "-5"}) == 0
    assert retry_after({"retry-after": "nan"}) is None and retry_after({"retry-after": "straks"}) is None
    assert retry_after({}) is None and retry_after(None) is None
    from datetime import UTC, datetime
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert retry_after({"retry-after": "Thu, 01 Jan 2026 12:05:00 GMT"}, now) == 300


# ------------------------------------------------------------------ ctx.fetch
def test_ctx_fetch_bindt_het_kluisgeheim_aan_de_indexer_en_telt_succes() -> None:
    ctx, requests = make_ctx(lambda r: reply(200, FEED))
    page = Demo().search(ctx, C.SearchQuery("tvsearch", "voorbeeld"))
    assert requests[0].url.params["apikey"] == SECRET and requests[0].url.host == "93.184.216.34"
    assert len(Demo().parse(page)) == 1 and ctx.limiter.usage()["in_flight"] == 0
    assert SECRET not in repr(ctx) and SECRET not in repr(Demo().authenticate(ctx))


def test_ontbrekend_geheim_is_auth_error_zonder_verzoek() -> None:
    ctx, requests = make_ctx(lambda r: reply(200), secret=None)
    with pytest.raises(EngineError) as caught:
        Demo().search(ctx, C.SearchQuery())
    assert caught.value.status == "auth_error" and requests == []


def test_auth_error_is_precies_een_poging_en_daarna_wacht_op_jou() -> None:
    ctx, requests = make_ctx(lambda r: reply(401, f"ongeldige sleutel {SECRET}".encode()))
    statuses = []
    for _ in range(5):
        with pytest.raises(EngineError) as caught:
            Demo().search(ctx, C.SearchQuery())
        statuses.append(caught.value.status)
        assert SECRET not in str(caught.value)
    assert statuses == ["auth_error"] + ["breaker_open"] * 4 and len(requests) == 1
    assert ctx.breakers.snapshot()["direct:demo"]["waits_for_owner"]


def test_challenge_stopt_en_wordt_gemeld() -> None:
    ctx, requests = make_ctx(lambda r: reply(403, b"<div class='h-captcha'></div>"))
    result = health.check(Demo(), ctx)
    assert result.status == "challenge_required" and len(requests) == 1
    assert health.check(Demo(), ctx).status == "breaker_open" and len(requests) == 1


def test_altijd_falende_bron_opent_de_onderbreker_en_adapters_herhalen_niet() -> None:
    ctx, requests = make_ctx(lambda r: reply(503))
    statuses = [health.check(Demo(), ctx).status for _ in range(20)]
    assert statuses == ["unavailable"] * 5 + ["breaker_open"] * 15 and len(requests) == 5


def test_429_met_retry_after_houdt_de_bron_tegen_zonder_storing_te_tellen() -> None:
    ctx, requests = make_ctx(lambda r: reply(429, headers={"retry-after": "300"}))
    assert [health.check(Demo(), ctx).status for _ in range(3)] == ["rate_limited"] * 3 and len(requests) == 1
    assert ctx.breakers.snapshot()["direct:demo"]["state"] == "closed"


def test_limiter_geldt_voor_elk_verzoek_van_de_adapter() -> None:
    ctx, requests = make_ctx(lambda r: reply(200, FEED), limits=RateSpec(per_minute=2))
    statuses = [health.check(Demo(), ctx).status for _ in range(4)]
    assert statuses == ["ok", "ok", "rate_limited", "rate_limited"] and len(requests) == 2


def test_toegangsklasse_bepaalt_het_adresbeleid() -> None:
    ctx, requests = make_ctx(lambda r: reply(200), access_class="K8")
    with pytest.raises(EngineError) as caught:
        ctx.fetch("https://indexer.example/")
    assert caught.value.status == "blocked_by_policy" and requests == []
    lan = {"transport": None, "resolver": lambda h, p: ["192.168.1.5"]}
    for access_class, expected in (("K1", "blocked_by_policy"), ("K4", "blocked_by_policy"), ("K7", "ok")):
        ctx, requests = make_ctx(lambda r: reply(200), access_class=access_class)
        ctx.fetch_options["resolver"] = lan["resolver"]
        try:
            ctx.fetch("https://indexer.example/")
            status = "ok"
        except EngineError as exc:
            status = exc.status
        assert status == expected, access_class
    assert C.AdapterContext("s", C.IndexerConfig("s", "https://x.example")).access_class == "K8"


def test_downloadlink_naar_intern_adres_wordt_geweigerd() -> None:
    ctx, requests = make_ctx(lambda r: reply(200))
    ctx.fetch_options["resolver"] = lambda h, p: ["10.0.0.7"] if h == "nas.lan" else ["93.184.216.34"]
    release = C.EngineRelease(protocol="usenet", source_id="direct:demo", origin="direct", title="t", guid="g",
                              download_url="https://nas.lan/admin/backup")
    with pytest.raises(EngineError) as caught:
        Demo().resolve_download(ctx, release)
    assert caught.value.status == "blocked_by_policy" and requests == []


# ------------------------------------------------------------------ gezondheid
def test_gezondheid_vangt_elke_fout_als_klasse_en_meldt_ongetelde_fouten() -> None:
    class Broken(Demo):
        def health(self, ctx: C.AdapterContext) -> C.HealthResult:
            raise RuntimeError(f"stuk met {SECRET}")

    class Coded(Demo):
        def health(self, ctx: C.AdapterContext) -> C.HealthResult:
            raise EngineError("auth_error", "Foutcode 100 in het antwoord")

    class Odd(Demo):
        def health(self, ctx: C.AdapterContext) -> C.HealthResult:
            return C.HealthResult("verzonnen")

    ctx, _ = make_ctx(lambda r: reply(200))
    result = health.check(Broken(), ctx)
    assert result.status == "error" and SECRET not in result.message and result.latency_ms is not None
    assert health.check(Odd(), ctx).status == "error"
    assert health.check(Coded(), ctx).status == "auth_error"
    assert ctx.breakers.snapshot()["direct:demo"]["waits_for_owner"]


def test_proef_zonder_adapter_stuurt_geen_geheim_en_telt_401_niet_als_wacht_op_jou() -> None:
    ctx, requests = make_ctx(lambda r: reply(401))
    result = health.probe(ctx)
    assert result.status == "ok" and "verbinding" in result.message
    assert SECRET not in str(requests[0].url) and "direct:demo" not in ctx.breakers.snapshot()
    ctx, _ = make_ctx(lambda r: reply(502))
    assert health.probe(ctx).status == "unavailable"
    ctx, _ = make_ctx(lambda r: reply(503, headers={"cf-mitigated": "challenge"}))
    assert health.probe(ctx).status == "challenge_required"


def test_bestaande_rij_wordt_een_context_met_bestaand_adresbeleid(monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"slug": "mijn-spotweb", "kind": "spotweb", "url": "http://spotweb.lan:8085/", "rate_per_min": 12,
           "daily_quota": 100}
    ctx = health.context_for({**row, "access_class": "K7"})  # eigen dienst op het LAN: alleen uitdrukkelijk K7
    assert (ctx.source_id, ctx.access_class, ctx.config.url) == ("spotweb:mijn-spotweb", "K7",
                                                                 "http://spotweb.lan:8085")
    # audit N5, B2: zonder (of met lege) klasse de strengste publieke klasse, nooit stilzwijgend K7
    assert health.context_for(row).access_class == "K1"
    assert health.context_for({**row, "access_class": None}).access_class == "K1"
    assert health.context_for({**row, "access_class": ""}).access_class == "K1"
    assert ctx.limits == RateSpec(per_minute=12, daily_quota=100)
    assert health.context_for({**row, "kind": "newznab"}).source_id == "direct:mijn-spotweb"
    monkeypatch.setattr(C, "ADAPTERS", {})
    monkeypatch.setattr(health, "ADAPTERS", C.ADAPTERS)  # zonder adapter: de kale bereikbaarheidsproef
    monkeypatch.setattr(health, "probe", lambda ctx: C.HealthResult("ok", "proef"))
    assert health.check_row(row) == ("probe", C.HealthResult("ok", "proef"))
