"""Gedeelde basis van de protocoladapters (spoor S2): authenticatie, categorietoewijzing, normalisatie van één
resultaat, het pad-taaltje van de declaratieve adapters en de downloadresolutie met inhoudscontrole.

Wat ``parse`` moet weten maar niet in ``RawPage`` staat (toegangsklasse, privé-tracker, veldtoewijzing), krijgt de
adapter bij het aanmaken mee; ``parse`` blijft daardoor zuiver. Zonder argumenten werkt elke adapter met veilige
standaarden (klasse K8 in het resultaat, geen veldtoewijzing)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from mso.domain import releasegate
from mso.domain.release import NormalizedRelease, infohashes_from_magnet, parse_title
from mso.features.indexer_engine import fetch as fetchlayer
from mso.features.indexer_engine.contract import (
    ACCESS_CLASSES,
    OTHER_CATEGORY,
    Adapter,
    AdapterContext,
    AuthSpec,
    AuthState,
    Capabilities,
    ConfigField,
    ConfigSchema,
    EngineRelease,
    Fetched,
    HealthResult,
    RawPage,
    SearchQuery,
)
from mso.features.indexer_engine.errors import FAILURE_STATUSES, EngineError, SourceError, classify
from mso.features.indexer_engine.fetch import FetchResult, Secrets

MAX_RESULTS = 1000          # resultaten per antwoord
MAX_TEXT = 500              # tekens per tekstveld
MAX_URL = 4096
MAX_SEGMENTS = 8            # diepte van een pad of selector
MAX_FIELDS = 32
MAX_WALK = 10_000           # knopen die één pad mag opleveren
MAX_UNMAPPED = 200          # verschillende onbekende categorieën in de telling
CHALLENGE_MARKS = fetchlayer._CHALLENGE_MARKS
XINCLUDE = fetchlayer.XINCLUDE
FIELDS = ("title", "guid", "download", "magnet", "info", "size", "date", "seeders", "leechers", "grabs", "files",
          "category", "infohash", "imdb_id", "tvdb_id", "tmdb_id")
# Auth die een gebruiker per indexer mag kiezen; de plaatsing volgt uit de soort.
_PLACEMENT = {"api_key": "query", "header": "header", "cookie_door_gebruiker": "cookie"}
_SECRET_FIELD = {"api_key": "api_key", "header": "header", "cookie_door_gebruiker": "cookie"}
_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SEGMENT_RE = re.compile(r"[\w-]{1,64}|\*")
_SIZE_RE = re.compile(r"([\d.,]+)\s*([kmgt]?)i?(?:b|bytes?)?", re.I)
_NZB_DOCTYPE_RE = re.compile(rb"<!DOCTYPE\s+nzb\s+PUBLIC\s+\"[^\"<>\[\]]*\"\s+\"[^\"<>\[\]]*\"\s*>")

# Namen zoals bronnen ze gebruiken → Newznab-standaard. Onbekend wordt 8000 en geteld (``unmapped``).
CATEGORY_NAMES: dict[str, int] = {
    "console": 1000, "games/console": 1000,
    "movies": 2000, "movie": 2000, "film": 2000, "films": 2000, "movies/foreign": 2010, "movies/other": 2020,
    "movies/sd": 2030, "movies/hd": 2040, "movies/uhd": 2045, "movies/4k": 2045, "movies/bluray": 2050,
    "movies/3d": 2060, "movies/web-dl": 2070,
    "audio": 3000, "music": 3000, "muziek": 3000, "audio/mp3": 3010, "audio/video": 3020,
    "audio/audiobook": 3030, "audiobooks": 3030, "audio/lossless": 3040,
    "pc": 4000, "software": 4000, "apps": 4000, "applications": 4000, "applicaties": 4000, "pc/games": 4050,
    "games": 4050, "spellen": 4050,
    "tv": 5000, "series": 5000, "serie": 5000, "tv shows": 5000, "television": 5000, "tv/foreign": 5020,
    "tv/sd": 5030, "tv/hd": 5040, "tv/uhd": 5045, "tv/4k": 5045, "tv/other": 5050, "tv/sport": 5060, "sport": 5060,
    "tv/anime": 5070, "anime": 5070, "tv/documentary": 5080, "documentary": 5080, "documentaires": 5080,
    "xxx": 6000, "adult": 6000, "erotiek": 6000,
    "books": 7000, "boeken": 7000, "boek": 7000, "books/ebook": 7020, "ebook": 7020, "ebooks": 7020,
    "books/comics": 7030, "comics": 7030,
    "other": 8000, "overig": 8000, "misc": 8000,
}


def local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def safe_xml(body: bytes, **limits: int) -> Any:
    """De ene XML-ingang van de ophaallaag (geen DTD, geen entiteiten, geen XInclude)."""
    return fetchlayer.parse_xml(body, **limits)


def clean_text(value: Any, limit: int = MAX_TEXT) -> str:
    """Eén regel platte tekst: geen stuurtekens, witruimte samengevoegd, begrensd in lengte."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())[:limit]


def clean_link(value: str) -> str | None:
    """Alleen http(s) met een host, of een relatief adres (wordt bij het ophalen tegen het basisadres gelegd).
    Elk ander schema (``file:``, ``javascript:``, ``data:`` …) vervalt."""
    link = "".join(str(value).split())
    if not link or len(link) > MAX_URL or "\\" in link:
        return None
    try:
        parts = urlsplit(link)
    except ValueError:
        return None
    if parts.scheme.lower() in ("http", "https"):
        return link if parts.hostname else None
    return link if not parts.scheme and ":" not in link.split("/", 1)[0] else None


def to_int(value: Any) -> int | None:
    text = str(value).strip().replace(",", "")
    try:
        number = int(float(text)) if text else None
    except (ValueError, OverflowError):
        return None
    return number if number is not None and 0 <= number < 2**62 else None


def parse_size(value: str) -> int | None:
    """Bytes als getal of met een eenheid ("1.4 GiB", "700 MB"); eenheden tellen binair, zoals trackers doen."""
    m = _SIZE_RE.fullmatch(value.strip())
    if not m:
        return None
    try:
        number = float(m.group(1).replace(",", "")) * 1024 ** " kmgt".index(m.group(2).lower() or " ")
    except ValueError:
        return None
    return int(number) if number < 2**62 else None


def parse_date(value: str) -> datetime | None:
    """ISO 8601, RFC 2822 of seconden sinds 1970. Geen relatieve tijden: ``parse`` kent geen klok."""
    text = value.strip()
    try:
        if text.isdigit():
            when = datetime.fromtimestamp(int(text), UTC)
        else:
            try:
                when = datetime.fromisoformat(text)
            except ValueError:
                when = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def strip_params(url: str, names: frozenset[str]) -> str:
    """Haal de eigen sleutelparameter uit een adres; de ophaallaag zet hem bij het ophalen terug."""
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in names]
    return urlunsplit(parts._replace(query=urlencode(kept)))


# ------------------------------------------------------------------ pad-taaltje: sleutel, index, *
def parse_path(path: str, *, attribute: bool = False) -> tuple[str, ...]:
    """``a.b.0.*`` → segmenten; met ``attribute`` mag het laatste segment ``@naam`` zijn. Geen filters, geen
    uitdrukkingen: alles daarbuiten is een weigering."""
    segments = tuple(path.split(".")) if path else ()
    if len(segments) > MAX_SEGMENTS:
        raise ValueError(f"pad te diep: {path!r}")
    for i, seg in enumerate(segments):
        is_attr = attribute and i == len(segments) - 1 and seg.startswith("@") and _NAME_RE.fullmatch(seg[1:])
        if not is_attr and not _SEGMENT_RE.fullmatch(seg):
            raise ValueError(f"ongeldig pad: {path!r}")
    return segments


def walk_json(node: Any, segments: tuple[str, ...]) -> list[Any]:
    current = [node]
    for seg in segments:
        found: list[Any] = []
        for n in current:
            if seg == "*":
                found.extend(n if isinstance(n, list) else n.values() if isinstance(n, dict) else ())
            elif isinstance(n, dict):
                if seg in n:
                    found.append(n[seg])
            elif isinstance(n, list) and seg.isdigit() and int(seg) < len(n):
                found.append(n[int(seg)])
            if len(found) > MAX_WALK:
                raise EngineError("definition_limit", "Pad levert te veel knopen op")
        current = found
    return current


def walk_xml(node: Any, segments: tuple[str, ...]) -> list[Any]:
    """Als ``walk_json`` op elementen (naam zonder naamruimte); ``@naam`` levert de attribuutwaarde."""
    current = [node]
    for seg in segments:
        found: list[Any] = []
        for n in current:
            if seg.startswith("@"):
                if n.get(seg[1:]) is not None:
                    found.append(n.get(seg[1:]))
            elif seg == "*":
                found.extend(n)
            elif seg.isdigit():
                if int(seg) < len(n):
                    found.append(n[int(seg)])
            else:
                found.extend(child for child in n if local(child.tag) == seg)
            if len(found) > MAX_WALK:
                raise EngineError("definition_limit", "Pad levert te veel knopen op")
        current = found
    return current


@dataclass(frozen=True)
class FieldMap:
    """Declaratieve inrichting van ``http_json``, ``http_xml`` en ``html``: alleen gegevens, nooit code.
    ``items`` wijst de rijen aan, ``fields`` per veld (uit ``FIELDS``) een pad of selector binnen de rij."""

    items: str
    fields: Mapping[str, str]
    protocol: str = "torrent"
    path: str = ""                                   # pad achter het basisadres
    query_param: str = "q"
    params: Mapping[str, str] = field(default_factory=dict)   # vaste parameters, geen geheimen
    categories: Mapping[str, int] = field(default_factory=dict)  # naam bij de bron → Newznab
    rss: bool = False                                # een vraag zonder zoekterm geeft de nieuwste releases

    def __post_init__(self) -> None:
        unknown = sorted(set(self.fields) - set(FIELDS))
        if unknown or "title" not in self.fields or len(self.fields) > MAX_FIELDS:
            raise ValueError(f"ongeldige velden in de toewijzing: {unknown or 'title ontbreekt'}")
        if self.protocol not in ("usenet", "torrent") or not _NAME_RE.fullmatch(self.query_param):
            raise ValueError("ongeldig protocol of ongeldige zoekparameter")
        if self.path and (not self.path.startswith("/") or "//" in self.path or clean_link(self.path) != self.path):
            raise ValueError("het zoekpad moet een pad op het eigen adres zijn")
        if len(self.params) > MAX_FIELDS or len(self.categories) > 500 or any(
                not isinstance(k, str) or not isinstance(v, str) or len(v) > MAX_TEXT or not _NAME_RE.fullmatch(k)
                for k, v in self.params.items()):
            raise ValueError("ongeldige vaste parameters of te veel categorieën")
        for name in self.params:
            ConfigSchema((ConfigField(name),))       # weigert een geheim als vaste parameter

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FieldMap:
        try:
            return cls(**data)
        except TypeError:
            raise ValueError("onbekend of ontbrekend veld in de toewijzing") from None


# ------------------------------------------------------------------ basisadapter
class BaseAdapter(Adapter):
    origin = "direct"
    protocol: str | None = None                      # None: per resultaat bepaald
    default_auth = "none"
    strip_query: frozenset[str] = frozenset()        # sleutelparameters die niet in het resultaat blijven

    def __init__(self, *, access_class: str = "K8", private: bool | None = None,
                 category_map: Mapping[str, int] | None = None) -> None:
        if access_class not in ACCESS_CLASSES:
            raise ValueError(f"onbekende toegangsklasse: {access_class}")
        self.access_class, self.private = access_class, private
        self.category_map = {str(k).strip().lower(): int(v) for k, v in (category_map or {}).items()}
        self.unmapped: Counter[str] = Counter()      # telling van onbekende categorieën (A §4.1)

    # Config
    extra_fields: tuple[ConfigField, ...] = ()

    def config_schema(self) -> ConfigSchema:
        return ConfigSchema((ConfigField("auth", label="Soort toegang"),
                             ConfigField("auth_name", label="Naam van parameter, kop of cookie"),
                             *self.extra_fields))

    # Auth
    def auth_spec(self) -> AuthSpec:
        return self._spec({})

    def _spec(self, options: Mapping[str, Any]) -> AuthSpec:
        kind = options.get("auth") or self.default_auth
        if kind == "none":
            return AuthSpec()
        if kind not in _PLACEMENT:                   # login_formulier: de ophaallaag kent alleen GET
            raise EngineError("auth_error", "Deze soort toegang wordt niet ondersteund")
        name = options.get("auth_name") or {"api_key": "apikey", "header": "X-Api-Key"}.get(kind, "")
        if name and not _NAME_RE.fullmatch(name):
            raise EngineError("auth_error", "Ongeldige naam voor de sleutel")
        return AuthSpec(kind, (_SECRET_FIELD[kind],), _PLACEMENT[kind], name)  # type: ignore[arg-type]

    def authenticate(self, ctx: AdapterContext) -> AuthState:
        """Sleutel, kop of het door de gebruiker aangeleverde (sessie)cookie, altijd uit de kluis. Een cookie
        mag als ``a=b; c=d`` zijn ingevoerd; een regeleinde of stuurteken is een weigering."""
        spec = self._spec(ctx.config.options)
        if spec.kind == "none":
            return Secrets()
        value = ctx.secret(spec.secret_fields[0]).strip()
        if not value.isprintable() or not value.isascii():
            raise EngineError("auth_error", "Het ingestelde geheim bevat ongeldige tekens")
        if spec.placement != "cookie":
            return Secrets(**{"params" if spec.placement == "query" else "headers": {spec.name: value}})
        pairs = [p.strip().partition("=") for p in value.split(";") if p.strip()]
        if "=" not in value:
            pairs = [(spec.name, "=", value)]
        if not pairs or any(not _NAME_RE.fullmatch(k) or not v for k, _, v in pairs):
            raise EngineError("auth_error", "Het ingestelde cookie is niet leesbaar")
        return Secrets(cookies={k: v for k, _, v in pairs})

    # Eén verzoek via de ophaallaag, met de eigen foutindeling
    def _get(self, ctx: AdapterContext, url: str, *, params: Mapping[str, str] | None = None,
             kind: str = "search", max_redirects: int = 0) -> FetchResult:
        # Geheimen alleen naar de oorsprong van de indexer zelf: een downloadlink uit een antwoord kan naar
        # een andere host wijzen en de ophaallaag bindt aan het eerste adres van het verzoek.
        own = fetchlayer._origin(url) == fetchlayer._origin(ctx.config.url)
        auth = self.authenticate(ctx) if own else Secrets()
        result = ctx.fetch(url, kind=kind, params=params, auth=auth, max_redirects=max_redirects,
                           raise_for_status=False)
        if result.magnet:                            # doorverwijzing naar een magnet: gegeven, niet gevolgd
            return result
        err = self.classify(result)
        if err.status != "ok":
            raise self._failed(ctx, err, auth, counted=classify(result).status in FAILURE_STATUSES)
        return result

    @staticmethod
    def _failed(ctx: AdapterContext, err: SourceError, auth: AuthState, *, counted: bool = False) -> EngineError:
        if not counted:                              # ctx.fetch telde alleen storingen al zelf
            if err.status in ("rate_limited", "quota_exhausted"):
                ctx.limiter.penalize(ctx.source_id, err.retry_after_s)
            ctx.breakers.record(ctx.source_id, err.status, err.retry_after_s)
        exc = EngineError(err.status, fetchlayer.scrub(err.message, auth.values()), err.retry_after_s)
        exc.recorded = True
        return exc

    def _page(self, ctx: AdapterContext, url: str, params: Mapping[str, str] | None = None) -> RawPage:
        result = self._get(ctx, url, params=params)
        return RawPage(ctx.source_id, result.body, result.content_type, result.status)

    # Health: standaard één lichte vraag via ``rss`` of een lege zoekvraag
    def health(self, ctx: AdapterContext) -> HealthResult:
        raw = self.rss(ctx, [], 1) if self.capabilities(ctx).rss else self.search(ctx, SearchQuery(limit=1))
        self.parse(raw)
        return HealthResult("ok")

    def capabilities(self, ctx: AdapterContext) -> Capabilities:
        return Capabilities()

    # Category Mapping
    def map_categories(self, native: list[str]) -> list[int]:
        out: list[int] = []
        for item in native:
            key = re.sub(r"\s*[>:|]\s*", "/", str(item).strip().lower())
            cat = self.category_map.get(key) or CATEGORY_NAMES.get(key) or super().map_categories([key])[0]
            if cat == OTHER_CATEGORY and key not in ("8000", "other", "overig", "misc") and (
                    key in self.unmapped or len(self.unmapped) < MAX_UNMAPPED):
                self.unmapped[key[:100]] += 1
            if cat not in out:
                out.append(cat)
        return out

    # Parsing: één genormaliseerd resultaat uit ruwe veldwaarden
    def build(self, source_id: str, values: Mapping[str, list[Any]], protocol: str | None = None
              ) -> EngineRelease | None:
        def first(name: str, limit: int = MAX_TEXT) -> str:
            found = [v for v in values.get(name) or [] if isinstance(v, str | int | float) and not isinstance(v, bool)]
            return clean_text(found[0], limit) if found else ""

        title = first("title")
        raw_link, magnet = first("download", MAX_URL), first("magnet", MAX_URL)
        if raw_link.lower().startswith("magnet:"):
            magnet, raw_link = magnet or raw_link, ""
        link = clean_link(raw_link)
        v1 = v2 = None
        if magnet:
            try:
                v1, v2 = infohashes_from_magnet(magnet, strict=True)
            except ValueError:
                magnet = ""
        infohash = first("infohash").lower()
        if re.fullmatch(r"[0-9a-f]{40}", infohash):
            v1 = v1 or infohash
        path = (link or "").split("?")[0].lower()
        protocol = protocol or self.protocol or (
            "torrent" if magnet or v1 or path.endswith(".torrent") else "usenet" if path.endswith(".nzb")
            else "torrent")
        if protocol == "usenet":
            magnet, v1, v2 = "", None, None
        if not title or not (link or magnet):
            return None                              # zonder titel of zonder toegestaan doel is er niets te doen
        if link and self.strip_query:
            link = strip_params(link, self.strip_query)
        native = [clean_text(c, 100) for c in values.get("category") or [] if isinstance(c, str | int)][:20]
        imdb = first("imdb_id").lower()
        imdb = f"tt{int(imdb):07d}" if imdb.isdigit() else imdb if re.fullmatch(r"tt\d{5,10}", imdb) else None
        info = clean_link(first("info", MAX_URL))
        release = EngineRelease(
            protocol=protocol, source_id=source_id, origin=self.origin, title=title,
            guid=first("guid") or (f"btih:{v1}" if v1 else link or title), download_url=link,
            info_url=info if info and urlsplit(info).scheme else None, infohash_v1=v1, infohash_v2=v2,
            size_bytes=parse_size(first("size")), publish_date=parse_date(first("date")),
            categories=self.map_categories(native), tvdb_id=to_int(first("tvdb_id")),
            tmdb_id=to_int(first("tmdb_id")), imdb_id=imdb, seeders=to_int(first("seeders")),
            leechers=to_int(first("leechers")), grabs=to_int(first("grabs")), files=to_int(first("files")),
            private=self.private if protocol == "torrent" else None, parsed=parse_title(title),
            adapter=self.name, native_categories=native, access_class=self.access_class,
            download_kind="nzb" if protocol == "usenet" else "torrent" if link else "magnet")
        if magnet:
            release.extra["magnet"] = magnet
        return release

    # Download Resolution
    def resolve_download(self, ctx: AdapterContext, release: NormalizedRelease) -> Fetched:
        """Levert NZB, .torrent of magnet. Het bestand is gecontroleerd op soort (eerste bytes), leesbaarheid,
        padnamen en uitvoerbare inhoud (``releasegate``); een weigering is ``blocked_by_policy`` of
        ``parse_error`` en bevat nooit een stuk van het bestand (de redenen staan in ``exc.reasons``)."""
        magnet = release.extra.get("magnet") if release.protocol == "torrent" else None
        if not release.download_url:
            if not magnet:
                raise EngineError("blocked_by_policy", "Dit resultaat heeft geen toegestaan downloadadres")
            return self._magnet(str(magnet), release)
        url = urljoin(ctx.config.url + "/", release.download_url)
        if clean_link(url) != url or not urlsplit(url).scheme:
            raise EngineError("blocked_by_policy", "Dit resultaat heeft geen toegestaan downloadadres")
        kind = "nzb" if release.protocol == "usenet" else "torrent"
        result = self._get(ctx, url, kind=kind, max_redirects=fetchlayer.MAX_REDIRECTS)
        return self.verified(result, kind, release)

    @classmethod
    def verified(cls, result: FetchResult, kind: str, release: NormalizedRelease) -> Fetched:
        """De keuring van een opgehaald downloadbestand, voor elke adapter gelijk (ook ``definition``): magnet uit
        een doorverwijzing gevalideerd, NZB/.torrent op soort en inhoud, en de releasepoort."""
        if result.magnet:
            if kind != "torrent":
                raise EngineError("parse_error", "De bron gaf een magnet in plaats van een NZB")
            return cls._magnet(result.magnet, release)
        try:
            if kind == "nzb":
                check_nzb(result.body)
            else:
                check_torrent(result.body, release.infohash_v1)
            releasegate.check_download(release.protocol, SimpleNamespace(content=result.body, final_url=None),
                                       title=release.title, media_category=release.media_category)
        except releasegate.Refused as exc:
            raise _refused(exc) from None
        return Fetched(kind, result.body, content_type=result.content_type)  # type: ignore[arg-type]

    @staticmethod
    def _magnet(magnet: str, release: NormalizedRelease) -> Fetched:
        try:
            v1, _ = infohashes_from_magnet(magnet, strict=True)
            if release.infohash_v1 and v1 and v1 != release.infohash_v1.lower():
                raise ValueError("andere identiteit dan aangekondigd")
            releasegate.check_download("torrent", SimpleNamespace(content=b"", final_url=magnet),
                                       title=release.title, media_category=release.media_category)
        except ValueError:
            raise EngineError("parse_error", "De magnet is niet leesbaar of wijkt af van het resultaat") from None
        except releasegate.Refused as exc:
            raise _refused(exc) from None
        return Fetched("magnet", magnet=magnet)


def _refused(exc: releasegate.Refused) -> EngineError:
    unreadable = exc.evidence.get("kind") == "unreadable"
    out = EngineError("parse_error" if unreadable else "blocked_by_policy",
                      "Het bestand is niet leesbaar" if unreadable else "Beleid weigert deze download")
    out.reasons = exc.reasons  # type: ignore[attr-defined]  # voor de audit; kan bestandsnamen bevatten
    out.refused = exc  # type: ignore[attr-defined]  # de zoekdienst geeft de weigering zelf door aan de vrager
    return out


def check_nzb(body: bytes) -> None:
    """Eerste bytes en vorm van een NZB. De gewone NZB-kop (``<!DOCTYPE nzb PUBLIC …>`` zonder eigen
    declaraties) wordt weggehaald en nooit opgehaald; elke andere DTD of entiteit weigert de ene XML-ingang."""
    head = body[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if not head.startswith((b"<?xml", b"<!doctype nzb", b"<nzb")):
        raise releasegate.Refused(["geen NZB ontvangen"], evidence={"kind": "unreadable"})
    try:
        root = safe_xml(_NZB_DOCTYPE_RE.sub(b"", body, count=1))
    except EngineError:
        raise releasegate.Refused(["NZB geweigerd of onleesbaar"], evidence={"kind": "unreadable"}) from None
    files = [el for el in root if local(el.tag) == "file"]
    if local(root.tag) != "nzb" or not files or not all(
            any(local(seg.tag) == "segment" and (seg.text or "").strip() for seg in f.iter()) for f in files):
        raise releasegate.Refused(["NZB zonder bestanden of segmenten"], evidence={"kind": "unreadable"})


def check_torrent(body: bytes, expected_v1: str | None = None) -> None:
    """Eerste byte, leesbaarheid, padnamen en (indien aangekondigd) de identiteit van een .torrent."""
    if not body.startswith(b"d"):
        raise releasegate.Refused(["geen torrentbestand ontvangen"], evidence={"kind": "unreadable"})
    payload = releasegate.torrent_payload(body)
    for name in [payload["name"], *payload["files"]]:
        parts = re.split(r"[/\\]", str(name))
        if ".." in parts or "" in parts or re.match(r"[A-Za-z]:", str(name)) or "\x00" in str(name):
            raise releasegate.Refused(["pad buiten de downloadmap"], content=True, keys=payload["keys"])
    if expected_v1 and f"btih:{expected_v1.lower()}" not in payload["keys"]:
        raise releasegate.Refused(["het bestand is een andere torrent dan aangekondigd"], keys=payload["keys"])
