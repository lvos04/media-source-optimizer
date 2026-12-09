"""Schaduwvergelijking (stap 6): dezelfde zoekvragen via Prowlarr en via de native indexer; per indexer en per
categorie de aantallen, de dekking, de latentie en wat ontbreekt. De resultaten worden alleen geteld, nooit gebruikt.

Vergelijken gebeurt op infohash en anders op de genormaliseerde titel: de guid verschilt per route en is hier
onbruikbaar. Dat is een meting, geen ontdubbeling van zoekresultaten."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

from mso.features.indexers import registry
from mso.features.prowlarr_migration.inventory import ProwlarrUnavailable, Reader, _rows, _text
from mso.features.search.models import SearchQuery
from mso.security import redact

CATEGORIES = {"movies": 2000, "tv": 5000, "tv-anime": 5070}
DEFAULT_QUERIES = [{"q": "", "category": "movies"}, {"q": "", "category": "tv"}]
MIN_COVERAGE = 0.9  # native moet minstens 90 % van de vondsten van Prowlarr hebben, anders is het een gat
LIMIT = 100
Found = list[dict[str, Any]]  # [{"title": ..., "infohash": ...}]


def _key(item: dict[str, Any]) -> str:
    return str(item.get("infohash") or "").lower() or re.sub(r"[^a-z0-9]+", "", str(item.get("title") or "").lower())


def via_prowlarr(reader: Reader, prowlarr_id: int, q: str, category: str) -> Found:
    rows = reader.get("search", {"query": q, "indexerIds": str(prowlarr_id), "type": "search",
                                 "categories": str(CATEGORIES[category]), "limit": str(LIMIT)})
    return [{"title": _text(r.get("title"), 300), "infohash": _text(r.get("infoHash"), 80)} for r in _rows(rows)]


def via_native(row: dict[str, Any], q: str, category: str) -> Found:
    found = registry.search(row, SearchQuery(q=q or None, newznab_cats=[CATEGORIES[category]], limit=LIMIT),
                            trace_header=None, limit=LIMIT)
    return [{"title": r.title, "infohash": r.infohash_v1 or r.infohash_v2} for r in found]


def _timed(call: Callable[[], Found]) -> tuple[Found, int, str | None]:
    start = time.monotonic()
    try:
        found, error = call(), None
    except ProwlarrUnavailable as exc:
        found, error = [], str(exc)
    except Exception as exc:  # een bron die faalt is een meetuitkomst, geen reden om de stap af te breken
        found, error = [], redact(str(getattr(exc, "message", exc)))[:200]
    return found, int((time.monotonic() - start) * 1000), error


def compare(reader: Reader, plan: list[dict[str, Any]], tested_ok: set[int], queries: list[dict[str, str]],
            native: Callable[[dict[str, Any], str, str], Found] = via_native) -> dict[str, Any]:
    per_indexer: list[dict[str, Any]] = []
    totals: dict[str, dict[str, set[str]]] = {}
    for p in plan:
        if p["mapping"] == "eigen_registratie" or not p["enabled"]:
            continue
        row = registry.get_row(p["slug"]) if p["slug"] and p["prowlarr_id"] in tested_ok else None
        cats: dict[str, dict[str, Any]] = {}
        for query in queries:
            cat = query["category"]
            theirs, their_ms, their_err = _timed(
                lambda q=query, pid=p["prowlarr_id"]: via_prowlarr(reader, pid, q["q"], q["category"]))
            if row is not None:
                ours, our_ms, our_err = _timed(lambda q=query, r=row: native(r, q["q"], q["category"]))
            else:
                ours, our_ms, our_err = [], None, "niet gemeten: geen werkende native tegenhanger"
            a, b = {_key(i): i["title"] for i in theirs}, {_key(i) for i in ours}
            c = cats.setdefault(cat, {"prowlarr": set(), "native": set(), "voorbeelden": [], "latentie_ms":
                                      {"prowlarr": [], "native": []}, "fouten": []})
            c["prowlarr"] |= set(a)
            c["native"] |= b
            c["voorbeelden"] += [t for k, t in a.items() if k not in b][:3]
            c["latentie_ms"]["prowlarr"].append(their_ms)
            c["latentie_ms"]["native"] += [] if our_ms is None else [our_ms]
            c["fouten"] += [e for e in (their_err and f"Prowlarr: {their_err}", our_err and f"native: {our_err}")
                            if e]
        for cat, c in cats.items():
            t = totals.setdefault(cat, {"prowlarr": set(), "native": set()})
            t["prowlarr"] |= c["prowlarr"]
            t["native"] |= c["native"]
        per_indexer.append({"prowlarr_id": p["prowlarr_id"], "name": p["name"], "slug": p["slug"],
                            "categorieen": {cat: _summary(c) for cat, c in cats.items()}})
    per_category = {cat: _summary(t) for cat, t in totals.items()}
    return {"vragen": queries, "per_indexer": per_indexer, "per_categorie": per_category,
            "drempel_dekking": MIN_COVERAGE,
            "gaten": sorted(cat for cat, s in per_category.items() if s["dekking"] < MIN_COVERAGE)}


def _summary(c: dict[str, Any]) -> dict[str, Any]:
    theirs, ours = c["prowlarr"], c["native"]
    lat = c.get("latentie_ms") or {}
    return {
        "prowlarr": len(theirs), "native": len(ours), "gedeeld": len(theirs & ours),
        "alleen_prowlarr": len(theirs - ours), "alleen_native": len(ours - theirs),
        "dekking": round(len(theirs & ours) / len(theirs), 3) if theirs else 1.0,
        "latentie_ms": {k: (sum(v) // len(v) if v else None) for k, v in lat.items()},
        "ontbreekt_bijvoorbeeld": list(dict.fromkeys(c.get("voorbeelden", [])))[:5],
        "fouten": list(dict.fromkeys(c.get("fouten", [])))[:5],
    }
