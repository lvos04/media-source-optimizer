"""Adaptercontract van de engine (architectuur §4.1) en het genormaliseerde resultaatmodel (§4.4).

De elf onderdelen: Config, Auth, Capabilities, Health, Search, RSS, Parsing, Category Mapping, Download
Resolution, Rate Limiting, Error Classification. Een adapter doet zelf geen netwerk (alles via ``ctx.fetch``),
kent geen database en herhaalt nooit; ``parse`` is zuiver (geen netwerk, klok of database)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine import fetch as fetchlayer
from mso.features.indexer_engine.breaker import BREAKERS, Breakers
from mso.features.indexer_engine.errors import FAILURE_STATUSES, EngineError, SourceError, classify
from mso.features.indexer_engine.fetch import FetchPolicy, FetchResult, Secrets
from mso.features.indexer_engine.ratelimit import LIMITER, IndexerLimiter, RateSpec

AUTH_KINDS = ("none", "api_key", "header", "cookie_door_gebruiker", "login_formulier")
ACCESS_CLASSES = ("K1", "K2", "K3", "K4", "K5", "K6", "K7", "K8")
DOWNLOAD_KINDS = ("nzb", "torrent", "magnet", "resolve")
MATCH_BASES = ("id", "titel_jaar", "titel")
OTHER_CATEGORY = 8000
_SECRET_WORDS = ("key", "token", "secret", "password", "passwd", "cookie", "pass")


# ------------------------------------------------------------------ Config
@dataclass(frozen=True)
class ConfigField:
    name: str
    type: Literal["str", "int", "bool"] = "str"
    required: bool = False
    default: Any = None
    label: str = ""


@dataclass(frozen=True)
class ConfigSchema:
    fields: tuple[ConfigField, ...] = ()

    def __post_init__(self) -> None:
        for f in self.fields:
            if any(word in f.name.lower() for word in _SECRET_WORDS):
                raise ValueError(f"geheim hoort in de kluis, niet in de configuratie: {f.name}")

    def clean(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Onbekend veld = weigering; types worden gecontroleerd, niet stil omgezet."""
        known = {f.name: f for f in self.fields}
        unknown = sorted(set(values) - set(known))
        if unknown:
            raise ValueError(f"onbekend veld: {unknown[0]}")
        out: dict[str, Any] = {}
        for f in self.fields:
            value = values.get(f.name, f.default)
            if value is None:
                if f.required:
                    raise ValueError(f"verplicht veld ontbreekt: {f.name}")
            elif type(value) is not {"str": str, "int": int, "bool": bool}[f.type]:
                raise ValueError(f"veld {f.name} heeft niet het type {f.type}")
            out[f.name] = value
        return out


@dataclass(frozen=True)
class IndexerConfig:
    slug: str
    url: str
    options: Mapping[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ Auth
@dataclass(frozen=True)
class AuthSpec:
    kind: str = "none"
    secret_fields: tuple[str, ...] = ()            # kluisvelden: indexer.<slug>.<veld>
    placement: Literal["query", "header", "cookie"] = "query"
    name: str = "apikey"                           # naam van de parameter, kop of het cookie

    def __post_init__(self) -> None:
        if self.kind not in AUTH_KINDS:
            raise ValueError(f"onbekende auth-soort: {self.kind}")


AuthState = Secrets  # de geheimen van één indexer, gebonden aan zijn oorsprong


# ------------------------------------------------------------------ overige typen
@dataclass(frozen=True)
class Capabilities:
    search_modes: tuple[str, ...] = ("search",)    # search | tvsearch | movie
    id_params: tuple[str, ...] = ()                # imdbid, tvdbid, tmdbid, ...
    categories: tuple[int, ...] = ()
    limit_default: int = 100
    limit_max: int = 100
    rss: bool = False
    text_modes: tuple[str, ...] | None = None      # zoekvormen die een zoekterm meesturen; None = alle search_modes


@dataclass(frozen=True)
class HealthResult:
    status: str                                    # een foutklasse uit errors.STATUSES
    message: str = ""
    latency_ms: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "message": self.message, "latency_ms": self.latency_ms}


@dataclass(frozen=True)
class SearchQuery:
    kind: Literal["search", "tvsearch", "movie"] = "search"
    q: str = ""
    categories: tuple[int, ...] = ()
    season: int | None = None
    episode: int | None = None
    imdb_id: str | None = None
    tvdb_id: int | None = None
    tmdb_id: int | None = None
    limit: int = 100
    offset: int = 0


@dataclass(frozen=True)
class RawPage:
    """Eén ongelezen antwoord plus wat ``parse`` nodig heeft om zuiver te blijven."""

    source_id: str
    body: bytes
    content_type: str = ""
    status: int = 200


@dataclass(frozen=True)
class Fetched:
    kind: Literal["nzb", "torrent", "magnet"]
    body: bytes = b""
    magnet: str | None = None
    content_type: str = ""


@dataclass
class EngineRelease(NormalizedRelease):
    """``NormalizedRelease`` met de aanvullingen uit §4.4 (alleen toegevoegd, niets hernoemd).
    Ontdubbeling blijft die van het bestaande model: op protocolidentiteit, nooit op titel."""

    adapter: str = ""
    definition_version: str = ""
    native_categories: list[str] = field(default_factory=list)
    access_class: str = "K8"                       # bij twijfel de strengste
    download_kind: str = "resolve"
    match_basis: str = "titel"
    freshness_s: float | None = None

    def __post_init__(self) -> None:
        if self.access_class not in ACCESS_CLASSES or self.download_kind not in DOWNLOAD_KINDS \
                or self.match_basis not in MATCH_BASES:
            raise ValueError("ongeldige waarde in het resultaatmodel")


# ------------------------------------------------------------------ context: de enige weg naar buiten
def _vault_secret(name: str) -> str | None:
    from mso.vault import get_vault

    return get_vault().get(name)


@dataclass
class AdapterContext:
    """Wat een adapter van de engine krijgt. ``fetch`` past voor elke adapter gelijk toe: stroomonderbreker,
    limiter, adresbeleid naar toegangsklasse, binding van geheimen aan de oorsprong en redactie."""

    source_id: str
    config: IndexerConfig
    access_class: str = "K8"
    limits: RateSpec = field(default_factory=RateSpec)
    allowed_hosts: frozenset[str] | None = None
    limiter: IndexerLimiter = field(default=LIMITER, repr=False)
    breakers: Breakers = field(default=BREAKERS, repr=False)
    secret_source: Callable[[str], str | None] = field(default=_vault_secret, repr=False)
    fetch_options: dict[str, Any] = field(default_factory=dict, repr=False)  # transport/resolver/clock (tests)

    def secret(self, veld: str) -> str:
        """Geheim uit de kluis onder ``indexer.<slug>.<veld>``; ontbreekt het, dan is dat ``auth_error``."""
        value = self.secret_source(f"indexer.{self.config.slug}.{veld}")
        if not value:
            raise EngineError("auth_error", f"Geheim '{veld}' is niet ingesteld")
        return value

    def fetch(self, url: str, *, kind: str = "search", params: Mapping[str, str] | None = None,
              headers: Mapping[str, str] | None = None, auth: AuthState | None = None,
              max_redirects: int = 0, raise_for_status: bool = True) -> FetchResult:
        """Eén verzoek, nooit herhaald. Met ``raise_for_status`` wordt elk niet-2xx-antwoord een
        ``EngineError`` met de klasse uit ``classify``; de fouttekst bevat geen geheim."""
        if self.access_class == "K8" or self.access_class not in ACCESS_CLASSES:
            raise EngineError("blocked_by_policy", "Toegangsklasse K8: deze bron wordt niet bevraagd")
        host = fetchlayer._origin(self.config.url)[1]
        self.breakers.check(self.source_id)
        try:
            self.limiter.acquire(self.source_id, host, self.limits)
        except EngineError:
            self.breakers.record(self.source_id, "rate_limited")  # geeft een halfopen proef weer vrij
            raise
        policy = FetchPolicy(public_only=self.access_class != "K7", max_redirects=max_redirects,
                             allowed_hosts=self.allowed_hosts)
        try:
            result = fetchlayer.fetch(url, policy=policy, kind=kind, params=params, headers=headers,
                                      secrets=auth, **self.fetch_options)
        except EngineError as exc:
            raise self._noted(exc.error, auth) from None
        finally:
            self.limiter.release(host)
        err = classify(result)
        if err.status == "ok":
            self.breakers.record(self.source_id, "ok")
        elif raise_for_status or err.status in FAILURE_STATUSES:
            noted = self._noted(err, auth)
            if raise_for_status:
                raise noted
        return result

    def _noted(self, err: SourceError, auth: AuthState | None) -> EngineError:
        if err.status == "rate_limited":
            self.limiter.penalize(self.source_id, err.retry_after_s)
        self.breakers.record(self.source_id, err.status, err.retry_after_s)
        out = EngineError(err.status, fetchlayer.scrub(err.message, auth.values() if auth else ()),
                          err.retry_after_s)
        out.recorded = True
        return out


# ------------------------------------------------------------------ het contract
class Adapter(ABC):
    """Basis van elke adapter. De handtekeningen zijn de afspraak waartegen de sporen bouwen."""

    name: str = ""

    # Config
    @abstractmethod
    def config_schema(self) -> ConfigSchema: ...

    def validate(self, cfg: dict[str, Any]) -> IndexerConfig:
        values = dict(cfg)
        slug, url = values.pop("slug", ""), values.pop("url", "")
        if not isinstance(slug, str) or not slug or not isinstance(url, str) or not url:
            raise ValueError("slug en url zijn verplicht")
        return IndexerConfig(slug, url.rstrip("/"), self.config_schema().clean(values))

    # Auth
    @abstractmethod
    def auth_spec(self) -> AuthSpec: ...

    def authenticate(self, ctx: AdapterContext) -> AuthState:
        """Standaard voor ``none``, ``api_key``, ``header`` en ``cookie_door_gebruiker``. Een
        ``login_formulier`` (alleen zonder challenge) vult de adapter zelf in."""
        spec = self.auth_spec()
        if spec.kind == "none":
            return Secrets()
        if spec.kind == "login_formulier" or len(spec.secret_fields) != 1:
            raise EngineError("auth_error", "Deze adapter moet authenticate zelf invullen")
        value = ctx.secret(spec.secret_fields[0])
        return Secrets(**{{"query": "params", "header": "headers", "cookie": "cookies"}[spec.placement]:
                          {spec.name: value}})

    # Capabilities
    @abstractmethod
    def capabilities(self, ctx: AdapterContext) -> Capabilities: ...

    # Health
    @abstractmethod
    def health(self, ctx: AdapterContext) -> HealthResult: ...

    # Search
    @abstractmethod
    def search(self, ctx: AdapterContext, query: SearchQuery) -> RawPage: ...

    # RSS
    def rss(self, ctx: AdapterContext, cats: list[int], limit: int) -> RawPage:
        raise EngineError("category_error", "Deze adapter heeft geen RSS")

    # Parsing
    @abstractmethod
    def parse(self, raw: RawPage) -> list[NormalizedRelease]: ...

    # Category Mapping
    def map_categories(self, native: list[str]) -> list[int]:
        """Standaard: een getal in het Newznab-bereik blijft staan; al het andere wordt 8000 (``other``)."""
        out: list[int] = []
        for item in native:
            text = str(item).strip()
            known = len(text) == 4 and text.isascii() and text.isdigit() and text[0] in "12345678"
            cat = int(text) if known else OTHER_CATEGORY
            if cat not in out:
                out.append(cat)
        return out

    # Download Resolution
    @abstractmethod
    def resolve_download(self, ctx: AdapterContext, release: NormalizedRelease) -> Fetched: ...

    # Rate Limiting
    def limits(self) -> RateSpec:
        return RateSpec()

    # Error Classification
    def classify(self, exc_or_response: Any) -> SourceError:
        return classify(exc_or_response)


ADAPTERS: dict[str, type[Adapter]] = {}


def register_adapter(cls: type[Adapter]) -> type[Adapter]:
    """Decorator: meldt een adapterklasse aan onder ``cls.name`` (uniek)."""
    if not cls.name or cls.name in ADAPTERS and ADAPTERS[cls.name] is not cls:
        raise ValueError(f"adapternaam ontbreekt of bestaat al: {cls.name!r}")
    ADAPTERS[cls.name] = cls
    return cls
