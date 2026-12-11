"""Meegeleverde definities voor open torrentbronnen (klasse K1): eigen werk van dit project (clean-room).

Herkomst: elke definitie hieronder is voor MSO geschreven op basis van de openbare beschrijving van de feed of API
van de bron zelf (RSS 2.0 met eigen naamruimte, of een gedocumenteerde JSON-API). Er is geen definitie, selector,
categorietabel of code overgenomen uit een ander project. Elke bron is publiek, zonder account, sleutel, challenge
of CAPTCHA; een bron achter een challenge komt hier nooit in (klasse K8).

De Update Manager laadt deze definities onder het register ``meegeleverd`` (``updater.ensure_bundled``), met de
volledige herkomstregel hieronder en de SHA-256 van elk bestand. Ze doorlopen dezelfde keuring als elke andere
definitie (``parser.parse`` en ``updater.compat``); een nieuwere of door de beheerder beheerde versie wordt nooit
overschreven."""

from __future__ import annotations

import hashlib
from typing import Any

REGISTER = "meegeleverd"
SOURCE = "MSO eigen werk (clean-room, apps/core/mso/features/indexer_definitions/bundled.py)"
LICENSE = "GPL-3.0-only"
RETRIEVED = "2026-12-11"  # datum waarop deze definities zijn geschreven
NOTE = "Geschreven naar de openbare feed- of API-beschrijving van de bron zelf; publiek, zonder account of challenge."

NYAA = """\
# Eigen werk van MSO (clean-room, GPL-3.0-only): publieke RSS-zoekfeed van Nyaa.
id: nyaa-si
name: Nyaa
description: Publieke anime-torrents via de RSS-zoekfeed (geen account, geen sleutel).
language: en-US
type: public
protocol: torrent
links:
  - https://nyaa.si
caps:
  categorymappings:
    - {id: 1_2, cat: 5070, desc: Anime - English-translated}
    - {id: 1_3, cat: 5070, desc: Anime - Non-English-translated}
    - {id: 1_4, cat: 5070, desc: Anime - Raw}
  modes:
    search: [q]
    tv-search: [q]
    movie-search: [q]
search:
  paths:
    - path: /
      response: {type: xml}
  inputs:
    page: rss
    q: "{{ .Keywords }}"
    c: 1_2
    f: 0
  rows:
    selector: rss.channel.item
  fields:
    title:
      selector: title
    download:
      selector: link
    details:
      selector: guid
    infohash:
      selector: infoHash
    size:
      selector: size
    seeders:
      selector: seeders
    leechers:
      selector: leechers
    grabs:
      selector: downloads
    category:
      selector: categoryId
    date:
      selector: pubDate
      filters:
        - {name: dateparse, args: "Mon, 02 Jan 2006 15:04:05 -0700"}
"""

SUBSPLEASE = """\
# Eigen werk van MSO (clean-room, GPL-3.0-only): publieke RSS-feed van SubsPlease (nieuwste afleveringen, 1080p).
id: subsplease-rss
name: SubsPlease
description: Nieuwste anime-afleveringen via de publieke RSS-feed met magnets (geen account, geen sleutel).
language: en-US
type: public
protocol: torrent
links:
  - https://subsplease.org
caps:
  categorymappings:
    - {id: anime, cat: 5070, desc: Anime}
  modes:
    tv-search: [q]
search:
  paths:
    - path: /rss/
      response: {type: xml}
  inputs:
    r: 1080
  rows:
    selector: rss.channel.item
  fields:
    title:
      selector: title
    magnet:
      selector: link
    infohash:
      selector: link
      filters:
        - {name: regexp, args: "btih:([0-9A-Fa-f]{40})"}
    size:
      selector: size
    date:
      selector: pubDate
      filters:
        - {name: dateparse, args: "Mon, 02 Jan 2006 15:04:05 -0700"}
"""

EZTV = """\
# Eigen werk van MSO (clean-room, GPL-3.0-only): openbare JSON-API van EZTV (series, op IMDb-nummer).
id: eztv-api
name: EZTV
description: Series via de openbare JSON-API; zoekt op IMDb-nummer, zonder nummer de nieuwste releases.
language: en-US
type: public
protocol: torrent
links:
  - https://eztvx.to
caps:
  categorymappings:
    - {id: tv, cat: 5000, desc: TV}
  modes:
    tv-search: [q, imdbid]
search:
  paths:
    - path: /api/get-torrents
      response: {type: json}
  inputs:
    limit: 50
    imdb_id: "{{ .Query.IMDBIDShort }}"
  rows:
    selector: torrents
  fields:
    title:
      selector: title
    magnet:
      selector: magnet_url
    download:
      selector: torrent_url
      optional: true
    details:
      selector: episode_url
      optional: true
    infohash:
      selector: hash
    size:
      selector: size_bytes
    seeders:
      selector: seeds
    leechers:
      selector: peers
    date:
      selector: date_released_unix
      filters:
        - {name: dateparse, args: unix}
    imdbid:
      selector: imdb_id
      filters:
        - {name: replace, args: [tt, ""]}
        - {name: prepend, args: tt}
"""

TORRENTS_CSV = """\
# Eigen werk van MSO (clean-room, GPL-3.0-only): openbare JSON-zoek-API van Torrents-CSV (open-source database).
id: torrents-csv
name: Torrents-CSV
description: Films, series en anime via de openbare zoek-API; zonder zoekterm de recente 1080p-releases.
language: en-US
type: public
protocol: torrent
links:
  - https://torrents-csv.com
caps:
  categorymappings: []
  modes:
    search: [q]
    tv-search: [q]
    movie-search: [q]
search:
  paths:
    - path: /service/search
      response: {type: json}
  inputs:
    q: "{{ if .Keywords }}{{ .Keywords }}{{ else }}1080p{{ end }}"
    size: 50
  rows:
    selector: torrents
  fields:
    title:
      selector: name
    infohash:
      selector: infohash
    size:
      selector: size_bytes
    seeders:
      selector: seeders
    leechers:
      selector: leechers
    grabs:
      selector: completed
      optional: true
    date:
      selector: created_unix
      filters:
        - {name: dateparse, args: unix}
"""

YTS = """\
# Eigen werk van MSO (clean-room, GPL-3.0-only): openbare JSON-API van YTS (films; eerste torrent per film).
id: yts-api
name: YTS
description: Films via de openbare JSON-API; zoekt op titel of IMDb-nummer, zonder term de nieuwste films.
language: en-US
type: public
protocol: torrent
links:
  - https://yts.mx
caps:
  categorymappings:
    - {id: movies, cat: 2000, desc: Movies}
  modes:
    search: [q]
    movie-search: [q, imdbid]
search:
  paths:
    - path: /api/v2/list_movies.json
      response: {type: json}
  inputs:
    query_term: "{{ if .Query.IMDBID }}{{ .Query.IMDBID }}{{ else }}{{ .Keywords }}{{ end }}"
    limit: 30
  rows:
    selector: data.movies
  fields:
    title:
      selector: title_long
    details:
      selector: url
    infohash:
      selector: torrents.0.hash
    size:
      selector: torrents.0.size_bytes
    seeders:
      selector: torrents.0.seeds
    leechers:
      selector: torrents.0.peers
    date:
      selector: torrents.0.date_uploaded_unix
      filters:
        - {name: dateparse, args: unix}
    imdbid:
      selector: imdb_code
"""

# id → (versie, inhoud). Een inhoudelijke wijziging krijgt een hogere versie: de Update Manager weigert dezelfde
# versie met andere inhoud.
DEFINITIONS: dict[str, tuple[int, str]] = {
    "nyaa-si": (1, NYAA),
    "subsplease-rss": (1, SUBSPLEASE),
    "eztv-api": (1, EZTV),
    "torrents-csv": (1, TORRENTS_CSV),
    "yts-api": (1, YTS),
}


def provenance() -> dict[str, Any]:
    """De herkomstregel (pariteit §5.3); de SHA-256 per bestand staat in de regel van het overzicht."""
    return {"source": SOURCE, "version": "1", "retrieved": RETRIEVED, "license": LICENSE, "modified": False,
            "note": NOTE}


def entries() -> list[dict[str, Any]]:
    """De regels voor het overzicht: id, versie, SHA-256 van het bestand en herkomst."""
    return [{"id": def_id, "version": version, "sha256": hashlib.sha256(text.encode()).hexdigest(),
             "provenance": provenance()} for def_id, (version, text) in DEFINITIONS.items()]
