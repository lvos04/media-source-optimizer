"""Adapterregister van de engine (spoor S2).

| Naam | Soort |
|---|---|
| ``newznab`` / ``torznab`` / ``spotweb`` | Newznab-vorm: caps, search, tvsearch, movie, rss, paginering |
| ``rss`` | feed zonder zoeken |
| ``http_json`` / ``http_xml`` / ``html`` | declaratieve veldtoewijzing (``FieldMap``) |

``REGISTRY`` en ``get_adapter`` werken direct. In het gedeelde ``contract.ADAPTERS`` (waar de gezondheidsroute
van S1 op kiest) komen de adapters pas met ``register_all()``: dat verandert bestaand gedrag (een bestaande
indexer krijgt dan een caps-vraag met sleutel in plaats van een kale bereikbaarheidsproef) en is daarom een
bewuste aansluitstap van golf 2, geen bijwerking van een import."""

from __future__ import annotations

from typing import Any

from mso.features.indexer_engine.adapters.common import CATEGORY_NAMES, FIELDS, BaseAdapter, FieldMap
from mso.features.indexer_engine.adapters.html import HtmlAdapter
from mso.features.indexer_engine.adapters.http_json import HttpJsonAdapter
from mso.features.indexer_engine.adapters.http_xml import HttpXmlAdapter
from mso.features.indexer_engine.adapters.newznab import NewznabAdapter
from mso.features.indexer_engine.adapters.rss import RssAdapter
from mso.features.indexer_engine.adapters.spotweb import SpotwebAdapter
from mso.features.indexer_engine.adapters.torznab import TorznabAdapter
from mso.features.indexer_engine.contract import ADAPTERS, Adapter, register_adapter

REGISTRY: dict[str, type[Adapter]] = {cls.name: cls for cls in (
    NewznabAdapter, TorznabAdapter, SpotwebAdapter, RssAdapter, HttpJsonAdapter, HttpXmlAdapter, HtmlAdapter)}


def register_all() -> dict[str, type[Adapter]]:
    """Meld alle adapters aan in ``contract.ADAPTERS`` (aansluitstap van golf 2)."""
    for cls in REGISTRY.values():
        register_adapter(cls)
    return ADAPTERS


def get_adapter(name: str, **kwargs: Any) -> Adapter:
    """Een adapter op naam, met wat ``parse`` moet weten (``access_class``, ``private``, ``category_map`` en
    voor de declaratieve adapters ``mapping``). Kent ook wat een ander spoor zelf in ``contract.ADAPTERS``
    aanmeldt (``definition``). Onbekende naam of ongeldige inrichting → ``ValueError``."""
    cls = REGISTRY.get(name) or ADAPTERS.get(name)
    if cls is None:
        raise ValueError(f"onbekende adapter: {name}")
    return cls(**kwargs)


__all__ = ["CATEGORY_NAMES", "FIELDS", "REGISTRY", "BaseAdapter", "FieldMap", "get_adapter", "register_all"]
