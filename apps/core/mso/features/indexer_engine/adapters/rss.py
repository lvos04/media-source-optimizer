"""RSS-feed-adapter (A §4.3): alleen het RSS-profiel, geen zoeken. De feedlezer hier (RSS 2.0 en Atom, met
``newznab:attr``/``torznab:attr``) is ook de lezer van de Newznab-, Torznab- en Spotweb-adapters."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.adapters.common import (
    MAX_RESULTS,
    BaseAdapter,
    EngineRelease,
    local,
    safe_xml,
    to_int,
)
from mso.features.indexer_engine.contract import AdapterContext, Capabilities, RawPage, SearchQuery
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexers.newznab_client import _freeleech

_TEXT_FIELDS = {"title": "title", "guid": "guid", "id": "guid", "comments": "info", "pubDate": "date",
                "updated": "date", "published": "date", "size": "size", "category": "category_text"}
_ATTR_FIELDS = {"size": "size", "magneturl": "magnet", "infohash": "infohash", "seeders": "seeders",
                "leechers": "leechers", "grabs": "grabs", "files": "files", "tvdbid": "tvdb_id",
                "tmdbid": "tmdb_id", "imdb": "imdb_id", "imdbid": "imdb_id", "usenetdate": "date",
                "category": "category"}
_TYPES = {"application/x-nzb": "usenet", "application/x-bittorrent": "torrent"}
_EXTRA = {"uploadvolumefactor": "upload_volume_factor", "minimumratio": "minimum_ratio",
          "minimumseedtime": "minimum_seed_time_s", "season": "season_attr", "episode": "episode_attr"}


class RssAdapter(BaseAdapter):
    name = "rss"

    def capabilities(self, ctx: AdapterContext) -> Capabilities:
        return Capabilities(search_modes=(), rss=True)

    def search(self, ctx: AdapterContext, query: SearchQuery) -> RawPage:
        raise EngineError("category_error", "Een RSS-feed kan niet zoeken")

    def rss(self, ctx: AdapterContext, cats: list[int], limit: int) -> RawPage:
        return self._page(ctx, ctx.config.url)       # het adres ís de feed; filteren doet de engine

    def _root(self, raw: RawPage) -> Any:
        return safe_xml(raw.body)

    def parse(self, raw: RawPage) -> list[NormalizedRelease]:
        root = self._root(raw)
        if local(root.tag) == "rss":
            items = [el for ch in root if local(ch.tag) == "channel" for el in ch if local(el.tag) == "item"]
        elif local(root.tag) == "feed":
            items = [el for el in root if local(el.tag) == "entry"]
        else:
            raise EngineError("parse_error", "Geen RSS- of Atom-feed")
        out: list[NormalizedRelease] = []
        for el in items[:MAX_RESULTS]:
            release = self._item(raw.source_id, el)
            if release is not None:
                out.append(release)
        return out

    def _item(self, source_id: str, el: Any) -> EngineRelease | None:
        v: dict[str, list[str]] = defaultdict(list)
        attrs: dict[str, str] = {}
        links: list[str] = []
        kind = ""
        for f in el:
            name, text = local(f.tag), (f.text or "").strip()
            if name == "attr":
                key, value = (f.get("name") or "").lower(), f.get("value") or ""
                attrs.setdefault(key, value)
                if key in _ATTR_FIELDS:                # grootte en datum uit een attribuut gaan vóór het element
                    found = v[_ATTR_FIELDS[key]]
                    found.insert(0 if key in ("size", "usenetdate") else len(found), value)
            elif name == "enclosure" or (name == "link" and f.get("rel") == "enclosure"):
                v["download"].insert(0, f.get("url") or f.get("href") or "")
                v["size"].append(f.get("length") or "")
                kind = kind or (f.get("type") or "").lower()
            elif name == "link":
                links.append(f.get("href") or text)
            elif name == "type" or (name.endswith("indexer") and f.get("type")):
                attrs.setdefault("type", (f.get("type") or text).lower())  # Jackett/Prowlarr: public|private
            elif name in _TEXT_FIELDS:
                v[_TEXT_FIELDS[name]].append(f.get("term") or text)
        for link in links:
            if link.lower().startswith("magnet:"):
                v["magnet"].append(link)
            else:
                v["info" if v["download"] else "download"].append(link)
        if not v["category"]:                        # zonder attributen gelden de namen van de bron
            v["category"] = v["category_text"]
        release = self.build(source_id, v, self.protocol or _TYPES.get(kind))
        if release is None:
            return None
        if release.protocol == "torrent":
            if self.private is None and attrs.get("type") in ("public", "private", "semi-private"):
                release.private = attrs["type"] != "public"
            peers = to_int(attrs.get("peers", ""))
            if release.leechers is None and peers is not None and release.seeders is not None:
                release.leechers = max(peers - release.seeders, 0)
            release.freeleech = _freeleech(attrs.get("downloadvolumefactor"), release.private, "torrent")
        for key, target in _EXTRA.items():
            if attrs.get(key):
                release.extra[target] = attrs[key][:50]
        release.extra["upstream_cats"] = [c for c in (to_int(x) for x in release.native_categories) if c]
        return release
