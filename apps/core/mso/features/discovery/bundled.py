"""Meegeleverde basiscatalogus: eigen werk van dit project (clean-room), onder de licentie van de repo.

Herkomst: elke regel hieronder is voor MSO geschreven op basis van de openbare protocolbeschrijvingen (Newznab-API,
Torznab, Spotweb, RSS 2.0). Er is geen regel, naam, adres of definitie overgenomen uit Jackett, Prowlarr of
Cardigann, en er staat geen bron in die een challenge of CAPTCHA vraagt (dat is klasse K8 en komt hier niet voor).

De regels zijn VOORBEELDEN op gereserveerde documentatienamen (``.example``, RFC 2606): één per protocolsoort en per
toegangsklasse K1-K6. Ze laten zien wat MSO per klasse zelf mag en wat het aan de eigenaar vraagt. Omdat het adres
niet bestaat, zet de workflow een voorbeeldregel nooit in proef en vraagt er geen account voor (``access.example``).
Een echte bron komt uit een catalogus van de beheerder of een vertrouwd kanaal, met zijn eigen herkomstregel.

Daarnaast staan er zes ECHTE open torrentbronnen in (klasse K1, ``OPEN_TORRENTS``): publiek, zonder account, sleutel,
challenge of CAPTCHA. Ook die regels zijn eigen werk; de definities achter de adapter ``definition`` staan in
``indexer_definitions/bundled.py`` en worden door de Update Manager gekeurd en geladen (``updater.ensure_bundled``).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

SOURCE = "MSO eigen werk (clean-room voorbeeld, apps/core/mso/features/discovery/bundled.py)"
LICENSE = "GPL-3.0-only"
VERSION = "1"
RETRIEVED = "2026-12-09"  # datum waarop deze regels zijn geschreven


def digest(entry: dict[str, Any]) -> str:
    """SHA-256 over de regel zonder zijn herkomst (vaste JSON-vorm)."""
    body = {k: v for k, v in entry.items() if k != "provenance"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _entry(cid: str, label: str, adapter: str, protocol: str, *, api_path: str = "/api",
           **access: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": cid, "label": label, "adapter": adapter, "protocol": protocol, "url": f"https://{cid}.example",
        "api_path": api_path, "languages": [], "categories": ["tv", "tv-anime", "movies", "movies-anime"],
        "scopes": ["normal", "anime"], "access": {**access, "example": True}}
    entry["provenance"] = {"source": SOURCE, "version": VERSION, "retrieved": RETRIEVED, "license": LICENSE,
                           "sha256": digest(entry), "modified": False}
    return entry


def _open_torrent(cid: str, label: str, url: str, scopes: list[str], categories: list[str], *,
                  adapter: str = "definition", definition_id: str | None = None,
                  api_path: str = "/api") -> dict[str, Any]:
    """Een echte open torrentbron (K1): geen voorbeeld, wel volledige herkomst en SHA-256."""
    entry: dict[str, Any] = {
        "id": cid, "label": label, "adapter": adapter, "protocol": "torrent", "url": url, "api_path": api_path,
        "languages": [], "categories": categories, "scopes": scopes, "access": {"kind": "open"}}
    if definition_id:
        entry["definition_id"] = definition_id
    entry["provenance"] = {"source": OPEN_SOURCE, "version": VERSION, "retrieved": OPEN_RETRIEVED,
                           "license": LICENSE, "sha256": digest(entry), "modified": False}
    return entry


OPEN_SOURCE = "MSO eigen werk (clean-room, open torrentbron, apps/core/mso/features/discovery/bundled.py)"
OPEN_RETRIEVED = "2026-12-11"
ANIME = ["tv-anime", "movies-anime"]
OPEN_TORRENTS = [
    _open_torrent("animetosho", "AnimeTosho", "https://feed.animetosho.org", ["anime"], ANIME, adapter="torznab"),
    _open_torrent("nyaa-si", "Nyaa", "https://nyaa.si", ["anime"], ANIME, definition_id="nyaa-si"),
    _open_torrent("subsplease", "SubsPlease", "https://subsplease.org", ["anime"], ["tv-anime"],
                  definition_id="subsplease-rss"),
    _open_torrent("eztv", "EZTV", "https://eztvx.to", ["normal"], ["tv"], definition_id="eztv-api"),
    _open_torrent("torrents-csv", "Torrents-CSV", "https://torrents-csv.com", ["normal", "anime"],
                  ["tv", "tv-anime", "movies", "movies-anime"], definition_id="torrents-csv"),
    _open_torrent("yts", "YTS", "https://yts.mx", ["normal"], ["movies"], definition_id="yts-api"),
]

EXAMPLES = [
    # K1: open, zonder account of sleutel; één per protocolsoort
    _entry("voorbeeld-open-newznab", "Voorbeeld: open Newznab-indexer", "newznab", "usenet", kind="open"),
    _entry("voorbeeld-open-torznab", "Voorbeeld: open Torznab-indexer", "torznab", "torrent", kind="open"),
    _entry("voorbeeld-open-spotweb", "Voorbeeld: open Spotweb", "spotweb", "usenet", kind="open"),
    _entry("voorbeeld-open-rss", "Voorbeeld: open RSS-feed", "rss", "torrent", api_path="/rss", kind="open"),
    # K2-K6: wat MSO vraagt of juist nalaat
    _entry("voorbeeld-gratis-account", "Voorbeeld: Newznab met gratis account", "newznab", "usenet",
           kind="free_account", account=True, api_key=True),
    _entry("voorbeeld-gratis-limiet", "Voorbeeld: Newznab met dagquotum", "newznab", "usenet",
           kind="free_limited", account=True, api_key=True, daily_quota=25),
    _entry("voorbeeld-betaald", "Voorbeeld: betaalde Newznab-indexer", "newznab", "usenet",
           kind="paid", account=True, api_key=True, paid=True),
    _entry("voorbeeld-uitnodiging", "Voorbeeld: Torznab op uitnodiging", "torznab", "torrent",
           kind="invite", account=True, api_key=True, invite_only=True),
    _entry("voorbeeld-prive-ratio", "Voorbeeld: privétracker met ratio", "torznab", "torrent",
           kind="private", account=True, api_key=True, ratio_required=True, seed_obligation=True),
]
ENTRIES = EXAMPLES + OPEN_TORRENTS
CATALOG: dict[str, Any] = {"catalog": "meegeleverd", "version": VERSION, "entries": ENTRIES}
