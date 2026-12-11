"""Adapter ``definition``: een indexer uit een gekeurde definitie (veilige Cardigann-subset, architectuur §4.3).

De adapter voert geen definitie uit: hij laat ``indexer_definitions.interpreter`` het verzoek bouwen en het
antwoord uitlezen, en doet zelf alleen het contract (S1). Elk verzoek gaat via ``ctx.fetch`` en uitsluitend naar
de hosts die de definitie declareert; een link uit een antwoord naar een andere host komt nooit in een resultaat."""

from __future__ import annotations

import hashlib
import itertools
import re
from dataclasses import replace
from datetime import datetime
from urllib.parse import quote

from mso.domain.release import NormalizedRelease, parse_title
from mso.features.indexer_definitions import interpreter
from mso.features.indexer_definitions.parser import Definition
from mso.features.indexer_engine.adapters.common import BaseAdapter
from mso.features.indexer_engine.contract import (
    OTHER_CATEGORY,
    Adapter,
    AdapterContext,
    AuthSpec,
    Capabilities,
    ConfigField,
    ConfigSchema,
    EngineRelease,
    Fetched,
    HealthResult,
    RawPage,
    SearchQuery,
    register_adapter,
)
from mso.features.indexer_engine.errors import FAILURE_STATUSES, EngineError

_AUTH = {"apikey": ("api_key", "query"), "header": ("header", "header"), "cookie": ("cookie_door_gebruiker", "cookie")}
_CHALLENGE_MARKS = (b"captcha", b"cf-chl", b"challenge-platform", b"cf_chl_", b"challenge-form")
_SIZE = re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*([kmgt]?)(i?)b?", re.I)
_UNITS = {"": 0, "k": 1, "m": 2, "g": 3, "t": 4}
_HASH = re.compile(r"[0-9a-fA-F]{40}")


CANARY_SHARE = 10  # één op de zoveel bindingen gebruikt de kanarieversie (als die er is): zo krijgt zij metingen
_turn = itertools.count(1)


def _resolve(definition_id: str, canary: bool) -> Definition | None:
    from mso.features.indexer_definitions import updater  # laat: de adapter zelf kent geen opslag

    return updater.MANAGER.definition_for(definition_id, canary=canary)


def _report(def_id: str, version: int, **counts: int) -> None:
    from mso.features.indexer_definitions import updater  # laat: zie hierboven

    updater.MANAGER.observe(def_id, version, **counts)


def _number(text: str | None) -> int | None:
    digits = re.sub(r"[^0-9]", "", (text or "")[:40])
    return int(digits) if digits and len(digits) <= 15 else None


def _size(text: str | None) -> int | None:
    match = _SIZE.fullmatch((text or "").strip()[:40])
    if match is None:
        return None
    base = 1024 if match[3] or match[2] else 1  # shortcut: KB/MB/GB tellen als 1024-tallen, zoals de meeste trackers
    return int(float(match[1].replace(",", ".")) * base ** _UNITS[match[2].lower()])


@register_adapter
class DefinitionAdapter(Adapter):
    name = "definition"

    def __init__(self, definition: Definition | None = None) -> None:
        self.definition = definition
        self._base = definition.links[0] if definition else ""
        self._hosts = definition.hosts if definition else frozenset()
        self._access = "K8"  # bij twijfel de strengste, tot een context de klasse geeft
        self._managed = False  # True: de definitie komt uit de Update Manager en haar uitkomsten tellen daar mee

    def observe(self, status: str, found: int = 0) -> None:
        """Uitkomst van één zoekverzoek naar de Update Manager (kanarie-oordeel en terugval). Alleen wat over de
        definitie zelf iets zegt telt: gelukt, storing van de bron of een onleesbaar antwoord; een limiet, quotum
        of weigering niet. Een meetfout mag het zoeken nooit raken."""
        if not self._managed or self.definition is None:
            return
        counts = ({"ok": 1, "found": int(found > 0)} if status == "ok" else {"parse_errors": 1}
                  if status == "parse_error" else {"failed": 1} if status in FAILURE_STATUSES else None)
        if counts:
            try:
                _report(self.definition.id, self.definition.version, **counts)
            except Exception:  # noqa: S110 - meten is bijzaak
                pass

    def _bind(self, ctx: AdapterContext | None = None) -> Definition:
        """De definitie van deze bron. Zonder vooraf meegegeven definitie komt de actieve (of, met de optie
        ``canary``, de kanarie-)versie uit de Update Manager."""
        if self.definition is None and ctx is not None:
            options = ctx.config.options
            canary = bool(options.get("canary")) or next(_turn) % CANARY_SHARE == 0
            self.definition = _resolve(str(options.get("definition_id") or ""), canary)
            self._managed = self.definition is not None
        if self.definition is None:
            raise EngineError("blocked_by_policy", "Geen actieve definitie voor deze bron")
        if ctx is not None:
            self._base, self._access = ctx.config.url, ctx.access_class
            self._hosts = interpreter.allowed_hosts(self.definition, ctx.config.url, ctx.access_class)
        return self.definition

    # Config
    def config_schema(self) -> ConfigSchema:
        own = [ConfigField(name, "bool" if kind == "checkbox" else "str", default=default)
               for name, kind, default in (self.definition.settings if self.definition else ())]
        return ConfigSchema((ConfigField("definition_id"), ConfigField("canary", "bool", default=False), *own))

    # Auth
    def auth_spec(self) -> AuthSpec:
        if self.definition is None or self.definition.login is None:
            return AuthSpec()
        method, name = self.definition.login
        kind, placement = _AUTH[method]
        return AuthSpec(kind, (method,), placement, name)  # type: ignore[arg-type]

    # Capabilities
    def capabilities(self, ctx: AdapterContext) -> Capabilities:
        defn = self._bind(ctx)
        ids = sorted({p for _, params in defn.modes for p in params if p.endswith("id")})
        # een vorm zonder parameters is alleen de lijst (RSS); een vorm zonder q zoekt alleen op id
        # rss: een vraag zonder zoekterm geeft de nieuwste releases (RSS-volgen van Sonarr/Radarr, readiness)
        return Capabilities(tuple(mode for mode, params in defn.modes if params), tuple(ids),
                            tuple(sorted({cat for _, cat in defn.categories})), rss=True,
                            text_modes=tuple(mode for mode, params in defn.modes if "q" in params))

    # Health
    def health(self, ctx: AdapterContext) -> HealthResult:
        """Eén vraag zonder zoekterm. Een geldig antwoord zonder resultaten is geen storing (een zoek-API kan een
        term verwachten); een fout van de bron, een challenge of een onleesbaar antwoord wel (``EngineError``)."""
        found = self.parse(self.rss(ctx, [], 1))
        return HealthResult("ok", f"Definitie {self._bind().label}: bron antwoordt, {len(found)} resultaten gelezen")

    # Search
    def search(self, ctx: AdapterContext, query: SearchQuery) -> RawPage:
        defn = self._bind(ctx)
        url, params, hosts = interpreter.build_request(defn, ctx.config.url, query, ctx.config.options,
                                                       ctx.access_class)
        scoped = replace(ctx, allowed_hosts=hosts)  # ook de ophaallaag weigert elke andere host
        result = scoped.fetch(url, params=params, auth=self.authenticate(scoped))
        return RawPage(ctx.source_id, result.body, result.content_type, result.status)

    # RSS
    def rss(self, ctx: AdapterContext, cats: list[int], limit: int) -> RawPage:
        return self.search(ctx, SearchQuery(categories=tuple(cats), limit=limit))

    # Parsing
    def parse(self, raw: RawPage) -> list[NormalizedRelease]:
        defn = self._bind()
        rows = interpreter.extract(defn, raw.body)
        out: list[NormalizedRelease] = []
        refused = 0
        for row in rows:
            release = self._release(defn, raw.source_id, row)
            if release is None:
                refused += 1
            else:
                out.append(release)
        if not out and refused:
            raise EngineError("blocked_by_policy", "Geen resultaat met een link binnen de adressen van de definitie")
        if not out and any(mark in raw.body[:8192].lower() for mark in _CHALLENGE_MARKS):
            raise EngineError("challenge_required", "De bron vraagt een challenge; MSO lost die niet op")
        return out

    def _release(self, defn: Definition, source_id: str, row: dict[str, str]) -> EngineRelease | None:
        magnet = row.get("magnet") or ""
        link = row.get("download") or ""
        if link.lower().startswith("magnet:"):
            magnet, link = link, ""
        if magnet and not magnet.lower().startswith("magnet:?"):
            magnet = ""
        download = interpreter.own_url(link, self._base, self._hosts) if link else None
        infohash = row.get("infohash", "").lower() if _HASH.fullmatch(row.get("infohash", "")) else None
        if not (download or magnet or infohash):
            return None  # geen link, een link naar een andere host, of een uitvoerbaar schema
        title = "".join(c for c in row["title"] if c.isprintable())[:500]
        if not download and not magnet and infohash and defn.protocol == "torrent":
            # een API die alleen de infohash geeft: de standaard-magnet, zodat downloaden altijd kan
            magnet = f"magnet:?xt=urn:btih:{infohash}&dn={quote(title, safe='')}"
        details = interpreter.own_url(row["details"], self._base, self._hosts) if row.get("details") else None
        when = None
        if row.get("date"):
            try:
                when = datetime.fromisoformat(row["date"])
            except ValueError:
                when = None
        native = [row["category"]] if row.get("category") else []
        identity = infohash or download or magnet
        release = EngineRelease(
            protocol=defn.protocol, source_id=source_id, origin="direct",
            title=title, parsed=parse_title(title),
            guid=hashlib.sha256(f"{defn.id}\n{identity}".encode()).hexdigest()[:40],
            download_url=download or magnet or None, info_url=details, infohash_v1=infohash,
            size_bytes=_size(row.get("size")), publish_date=when, categories=self.map_categories(native),
            seeders=_number(row.get("seeders")), leechers=_number(row.get("leechers")),
            grabs=_number(row.get("grabs")), files=_number(row.get("files")),
            imdb_id=row.get("imdbid") if re.fullmatch(r"tt\d{5,10}", row.get("imdbid", "")) else None,
            tvdb_id=_number(row.get("tvdbid")), tmdb_id=_number(row.get("tmdbid")),
            adapter=self.name, definition_version=defn.label, native_categories=native, access_class=self._access,
            download_kind="magnet" if not download else ("nzb" if defn.protocol == "usenet" else "torrent"),
            match_basis="titel")
        if magnet:
            release.extra["magnet"] = magnet  # zoals de andere adapters: de feeds tonen de magnet ernaast
        return release

    # Category Mapping
    def map_categories(self, native: list[str]) -> list[int]:
        table = dict(self.definition.categories) if self.definition else {}
        return list(dict.fromkeys(table.get(str(item).strip(), OTHER_CATEGORY) for item in native))

    # Download Resolution
    def resolve_download(self, ctx: AdapterContext, release: NormalizedRelease) -> Fetched:
        """Zelfde keuring als ``BaseAdapter.resolve_download`` (NZB/.torrent-controle, releasepoort, magnet
        gevalideerd), plus de eigen grens: alleen hosts die de definitie declareert."""
        self._bind(ctx)
        url = release.download_url or str(release.extra.get("magnet") or "")
        if url.lower().startswith("magnet:"):
            if release.protocol != "torrent":
                raise EngineError("parse_error", "De bron gaf een magnet in plaats van een NZB")
            return BaseAdapter._magnet(url, release)
        own = interpreter.own_url(url, ctx.config.url, self._hosts) if url else None
        if own is None:
            raise EngineError("blocked_by_policy", "Downloadlink wijst buiten de adressen van de definitie")
        kind = "nzb" if release.protocol == "usenet" else "torrent"
        scoped = replace(ctx, allowed_hosts=self._hosts)
        auth = self.authenticate(scoped)
        result = scoped.fetch(own, kind=kind, auth=auth, max_redirects=2, raise_for_status=False)
        if not result.magnet:  # een doorverwijzing naar een magnet is een antwoord, geen fout (zoals BaseAdapter._get)
            err = self.classify(result)
            if err.status != "ok":
                raise BaseAdapter._failed(scoped, err, auth, counted=err.status in FAILURE_STATUSES)
        return BaseAdapter.verified(result, kind, release)
