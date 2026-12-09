"""Torznab-adapter: Newznab-vorm voor torrents. Seeders, leechers (of peers − seeders), freeleech
(``downloadvolumefactor`` 0 op een privé-tracker), uploadfactor en minimale ratio/seedtijd leest de gedeelde
feedlezer; de downloadresolutie levert een gecontroleerde .torrent of, zonder bestand, de magnet."""

from __future__ import annotations

from mso.features.indexer_engine.adapters.newznab import NewznabAdapter


class TorznabAdapter(NewznabAdapter):
    name = "torznab"
    protocol = "torrent"
