"""Generieke HTTP/JSON-adapter (A §4.3): declaratieve veldtoewijzing (pad → veld) met het vaste pad-taaltje
(sleutel, index, ``*``). Begrensd in antwoordgrootte, nestdiepte, padlengte en aantal resultaten."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.adapters.common import MAX_RESULTS, BaseAdapter, FieldMap, parse_path, walk_json
from mso.features.indexer_engine.contract import AdapterContext, Capabilities, RawPage, SearchQuery
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.fetch import MIB, parse_json

MAX_BODY = 4 * MIB
MAX_DEPTH = 32


class MappedAdapter(BaseAdapter):
    """Basis van de drie declaratieve adapters: zoeken is één GET op het eigen adres met de zoekterm in één
    parameter; de veldtoewijzing is bij het aanmaken al volledig gecontroleerd."""

    attribute_paths = False

    def __init__(self, mapping: FieldMap | Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        self.mapping = mapping if isinstance(mapping, FieldMap) or mapping is None else FieldMap.from_dict(mapping)
        if self.mapping is not None:
            kwargs.setdefault("category_map", self.mapping.categories)
            self.protocol = self.mapping.protocol
            self.items = self._compile(self.mapping.items)
            self.paths = {name: self._compile(path, field=True) for name, path in self.mapping.fields.items()}
        super().__init__(**kwargs)

    def _compile(self, path: str, *, field: bool = False) -> Any:
        return parse_path(path, attribute=field and self.attribute_paths)

    def _mapping(self) -> FieldMap:
        if self.mapping is None:
            raise EngineError("error", "Deze adapter heeft nog geen veldtoewijzing")
        return self.mapping

    def capabilities(self, ctx: AdapterContext) -> Capabilities:
        return Capabilities(rss=self._mapping().rss)

    def search(self, ctx: AdapterContext, query: SearchQuery) -> RawPage:
        mapping, q = self._mapping(), query.q.strip()
        if query.kind == "tvsearch" and query.season is not None:
            q += f" S{query.season:02d}" + (f"E{query.episode:02d}" if query.episode is not None else "")
        if not q and not mapping.rss:
            raise EngineError("category_error", "Deze bron heeft een zoekterm nodig")
        return self._page(ctx, ctx.config.url + mapping.path,
                          dict(mapping.params) | ({mapping.query_param: q.strip()} if q else {}))

    def rss(self, ctx: AdapterContext, cats: list[int], limit: int) -> RawPage:
        if not self._mapping().rss:
            return super().rss(ctx, cats, limit)
        return self.search(ctx, SearchQuery(limit=limit))

    def _check(self, raw: RawPage) -> None:
        self._mapping()
        if len(raw.body) > MAX_BODY:
            raise EngineError("too_large", "Antwoord te groot voor deze adapter")

    def _rows(self, raw: RawPage) -> list[Any]:
        raise NotImplementedError

    def _values(self, row: Any) -> dict[str, list[Any]]:
        raise NotImplementedError

    def parse(self, raw: RawPage) -> list[NormalizedRelease]:
        self._check(raw)
        releases = (self.build(raw.source_id, self._values(row)) for row in self._rows(raw)[:MAX_RESULTS])
        return [r for r in releases if r is not None]


class HttpJsonAdapter(MappedAdapter):
    name = "http_json"

    def _rows(self, raw: RawPage) -> list[Any]:
        return [row for row in walk_json(parse_json(raw.body, max_depth=MAX_DEPTH), self.items)
                if isinstance(row, dict)]

    def _values(self, row: Any) -> dict[str, list[Any]]:
        return {name: walk_json(row, path) for name, path in self.paths.items()}
