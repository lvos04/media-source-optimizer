"""XML-gebaseerde indexer-adapter (A §4.3): dezelfde declaratieve veldtoewijzing als ``http_json``, met een
XPath-loos pad (elementnaam, index, ``*``, als laatste ``@attribuut``). XML komt alleen binnen via de ene ingang
van de ophaallaag: geen DTD, geen entiteiten, geen externe verwijzingen; hier met strengere grenzen op nesting
en aantal knopen dan voor de feedadapters."""

from __future__ import annotations

from typing import Any

from mso.features.indexer_engine.adapters.common import safe_xml, walk_xml
from mso.features.indexer_engine.adapters.http_json import MappedAdapter
from mso.features.indexer_engine.contract import RawPage

MAX_NODES = 50_000
MAX_DEPTH = 32


class HttpXmlAdapter(MappedAdapter):
    name = "http_xml"
    attribute_paths = True

    def _rows(self, raw: RawPage) -> list[Any]:
        return walk_xml(safe_xml(raw.body, max_nodes=MAX_NODES, max_depth=MAX_DEPTH), self.items)

    def _values(self, row: Any) -> dict[str, list[Any]]:
        return {name: [v if isinstance(v, str) else "".join(v.itertext()) for v in walk_xml(row, path)]
                for name, path in self.paths.items()}
