"""Newznab-adapter: caps, search, tvsearch, movie, rss, paginering en NZB-resolutie. De bestaande zuivere
lezers uit ``features/indexers/newznab_client`` (caps, foutcodes) worden hergebruikt; XML komt alleen binnen via
de ene ingang van de ophaallaag (geen DTD, geen entiteiten)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl

from mso.features.indexer_engine.adapters.common import local, safe_xml, to_int
from mso.features.indexer_engine.adapters.rss import RssAdapter
from mso.features.indexer_engine.contract import (
    AdapterContext,
    Capabilities,
    ConfigField,
    HealthResult,
    RawPage,
    SearchQuery,
)
from mso.features.indexer_engine.errors import EngineError, SourceError, classify
from mso.features.indexers.newznab_client import caps_category_ids, error_status, parse_caps

_ID_PARAMS = ("tvdbid", "imdbid", "tmdbid", "rid", "tvmazeid", "traktid")
_ERROR_TEXT = {"auth_error": "De indexer weigert de sleutel of het account",
               "rate_limited": "De indexer begrenst het aantal verzoeken",
               "quota_exhausted": "Het dagquotum bij de indexer is op",
               "category_error": "De indexer kent deze zoekvorm of categorie niet"}


def error_document(body: bytes) -> tuple[int, str] | None:
    """``<error code=".." description=".."/>`` → (code, omschrijving in kleine letters); anders ``None``."""
    if not body[:512].lstrip().startswith(b"<") or len(body) > 65536:
        return None
    try:
        root = safe_xml(body, max_nodes=100)
    except EngineError:
        return None
    if local(root.tag) != "error":
        return None
    return to_int(root.get("code") or "") or 900, (root.get("description") or "").lower()


class NewznabAdapter(RssAdapter):
    name = "newznab"
    protocol: str | None = "usenet"
    default_auth = "api_key"
    default_api_path = "/api"
    strip_query = frozenset({"apikey", "api_key"})
    extra_fields = (ConfigField("api_path", label="API-pad"),)

    def _api(self, ctx: AdapterContext, params: dict[str, str]) -> tuple[str, dict[str, str]]:
        path, _, fixed = str(ctx.config.options.get("api_path") or self.default_api_path).partition("?")
        return ctx.config.url + "/" + path.lstrip("/"), dict(parse_qsl(fixed)) | params

    # Capabilities
    def caps_document(self, ctx: AdapterContext) -> dict[str, Any]:
        """Het caps-document in de vorm die ``direct_indexers.caps`` bewaart."""
        root = self._root(self._page(ctx, *self._api(ctx, {"t": "caps"})))
        if local(root.tag) != "caps":
            raise EngineError("parse_error", "Geen geldig caps-document")
        return parse_caps(root)

    def capabilities(self, ctx: AdapterContext) -> Capabilities:
        caps = self.caps_document(ctx)
        searching = caps["searching"]
        modes = tuple(mode for mode, key in (("search", "search"), ("tvsearch", "tv-search"),
                                             ("movie", "movie-search")) if searching.get(key, {}).get("available"))
        ids = {p for s in searching.values() if s.get("available") for p in s.get("params", [])}
        limit_max = min(max(caps["limits"].get("max") or 100, 1), 1000)
        return Capabilities(modes or ("search",), tuple(p for p in _ID_PARAMS if p in ids),
                            tuple(sorted(caps_category_ids(caps))),
                            min(max(caps["limits"].get("default") or limit_max, 1), limit_max), limit_max, rss=True)

    def health(self, ctx: AdapterContext) -> HealthResult:
        self.capabilities(ctx)
        return HealthResult("ok")

    # Search: één pagina
    def search(self, ctx: AdapterContext, query: SearchQuery) -> RawPage:
        params = {"t": query.kind, "extended": "1", "limit": str(min(max(query.limit, 1), 1000)),
                  "offset": str(max(query.offset, 0))}
        ids: dict[str, Any] = {}
        if query.kind == "tvsearch":
            ids = {"season": query.season, "ep": query.episode, "tvdbid": query.tvdb_id,
                   "imdbid": (query.imdb_id or "").removeprefix("tt")}
        elif query.kind == "movie":
            ids = {"imdbid": (query.imdb_id or "").removeprefix("tt"), "tmdbid": query.tmdb_id}
        params.update({k: str(v) for k, v in ids.items() if v not in (None, "")})
        if query.q.strip():
            params["q"] = query.q.strip()
        if query.categories:
            params["cat"] = ",".join(str(int(c)) for c in query.categories)
        return self._page(ctx, *self._api(ctx, params))

    def rss(self, ctx: AdapterContext, cats: list[int], limit: int) -> RawPage:
        return self.search(ctx, SearchQuery(categories=tuple(cats), limit=limit))

    # Paginering: de engine vraagt de volgende pagina; een adapter herhaalt niet zelf
    def next_page(self, query: SearchQuery, raw: RawPage) -> SearchQuery | None:
        """De vraag voor de volgende pagina, of ``None`` als de bron niets meer heeft (of het niet meldt)."""
        root = self._root(raw)
        count = sum(1 for el in root.iter() if local(el.tag) == "item")
        response = next((el for el in root.iter() if local(el.tag) == "response"), None)
        total = to_int(response.get("total") or "") if response is not None else None
        offset = (to_int(response.get("offset") or "") if response is not None else None) or query.offset
        if not count or total is None or offset + count >= total:
            return None
        return replace(query, offset=offset + count)

    # Parsing: een foutdocument is een foutklasse, nooit een leeg resultaat
    def _root(self, raw: RawPage) -> Any:
        root = safe_xml(raw.body)
        if local(root.tag) == "error":
            raise EngineError(*self._error(to_int(root.get("code") or "") or 900,
                                           (root.get("description") or "").lower()))
        return root

    # Error Classification
    @staticmethod
    def _error(code: int, description: str, retry_after_s: float | None = None) -> tuple[str, str, float | None]:
        status = error_status(code, description)
        if status == "rate_limited" and any(w in description for w in ("daily", "quota", "download limit")):
            status = "quota_exhausted"
        return status, f"{_ERROR_TEXT.get(status, 'De indexer meldt een fout')} (code {code})", retry_after_s

    def classify(self, exc_or_response: Any) -> SourceError:
        """Verfijnt de standaardindeling met de Newznab-foutcodes, ook als die met HTTP 200 komen."""
        base = classify(exc_or_response)
        body = getattr(exc_or_response, "body", None)
        if base.status == "challenge_required" or not isinstance(body, bytes):
            return base
        found = error_document(body)
        return SourceError(*self._error(*found, base.retry_after_s)) if found else base
