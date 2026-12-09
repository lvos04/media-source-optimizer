"""Tijdelijke, alleen-lezen verbinding met Prowlarr en de beveiligde inventaris (stap 2).

- Elk verzoek gaat via de veilige ophaallaag van de engine (``indexer_engine.fetch``). Die kent alleen GET: de
  assistent kán in Prowlarr dus niets wijzigen of verwijderen.
- De API-sleutel van Prowlarr staat alleen in de kluis en gaat alleen als kop naar Prowlarr zelf.
- Uit elk antwoord wordt een vaste lijst velden overgenomen. Veldwaarden die een geheim kunnen zijn (sleutel,
  cookie, wachtwoord, passkey) worden nooit gelezen: alleen de naam van het veld blijft, als "is ingesteld"."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from mso.features.indexer_engine import fetch
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexers import prowlarr_sync

TRANSPORT: httpx.BaseTransport | None = None  # alleen tests zetten dit (gemockte Prowlarr)
MAX_ITEMS = 500
# Niet-geheime getalinstellingen die Prowlarr per indexer kent; al het andere wordt niet gelezen.
SAFE_NUMBERS = ("queryLimit", "grabLimit", "limitsUnit", "minimumSeeders", "seedRatio", "seedTime")
_AUTH_HINTS = ("key", "pass", "cookie", "token", "secret", "user", "pid", "rsskey")
_FIELD_NAME = re.compile(r"^[A-Za-z0-9_.]{1,60}$")
_SECRET_SEGMENT = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_-]{20,}$")


class ProwlarrUnavailable(Exception):
    """Prowlarr is niet te lezen. De tekst bevat nooit de sleutel of een volledig adres."""


def vault_name(run_id: int) -> str:
    return f"prowlarr_migration.{run_id}.api_key"


class Reader:
    """Alleen-lezen ingang naar de Prowlarr-API. Heeft bewust geen schrijfmethode."""

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base = base_url.rstrip("/")
        self._key = api_key

    def __repr__(self) -> str:
        return "Reader(***)"

    def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        try:
            res = fetch.fetch(f"{self.base}/api/v1/{path}", policy=fetch.FetchPolicy(public_only=False),
                              params=params, secrets=fetch.Secrets(headers={"X-Api-Key": self._key}),
                              transport=TRANSPORT)
            if res.status in (401, 403):
                raise ProwlarrUnavailable("Prowlarr weigert de API-sleutel")
            if res.status != 200:
                raise ProwlarrUnavailable(f"Prowlarr antwoordt met HTTP {res.status} op {path}")
            return fetch.parse_json(res.body)
        except EngineError as exc:
            raise ProwlarrUnavailable(fetch.scrub(str(exc), [self._key])) from None


def _text(value: Any, n: int = 120) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value if value is not None else ""))[:n].strip()


def _rows(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)][:MAX_ITEMS] if isinstance(value, list) else []


def _int(value: Any, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def clean_url(raw: Any) -> tuple[str, bool]:
    """Adres zonder inloggegevens, query of fragment. Tweede waarde: er stond iets geheims in (dan niet bruikbaar)."""
    try:
        parts = urlsplit(str(raw or "").strip())
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "", False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "", False
    segments = [s for s in parts.path.split("/") if s]
    secret = bool(parts.username or parts.password or parts.query) or any(_SECRET_SEGMENT.match(s) for s in segments)
    path = "" if secret else "/".join(segments)
    return f"{parts.scheme}://{parts.hostname}{port}" + (f"/{path}" if path else ""), secret


def _fields(rec: dict[str, Any]) -> dict[str, Any]:
    """Vaste lijst uit ``fields``: adres, pad, veilige getallen en de *namen* van ingevulde auth-velden."""
    out: dict[str, Any] = {"settings": {}, "auth_fields": [], "captcha": False, "base_url": "", "api_path": ""}
    for f in _rows(rec.get("fields")):
        name = str(f.get("name") or "")
        if not _FIELD_NAME.match(name):
            continue
        short, low, value = name.split(".")[-1], name.lower(), f.get("value")
        if "captcha" in low or "flaresolverr" in low or "cf_clearance" in low:
            out["captcha"] = True
        if short == "baseUrl":
            out["base_url"] = value
        elif short == "apiPath" and isinstance(value, str) and re.fullmatch(r"/[A-Za-z0-9/_.-]{0,80}", value):
            out["api_path"] = value
        elif short in SAFE_NUMBERS:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out["settings"][short] = value
        elif any(h in low for h in _AUTH_HINTS) and value not in (None, "", False) and len(out["auth_fields"]) < 12:
            out["auth_fields"].append(name)  # alleen de naam; de waarde wordt nergens bewaard
    return out


def _indexer(rec: dict[str, Any], tmap: dict[int, str], proxies: dict[str, dict[str, Any]],
             stats: dict[int, dict[str, Any]]) -> dict[str, Any]:
    rec = {**rec, "tags": [t for t in rec.get("tags") or [] if isinstance(t, int) and not isinstance(t, bool)]
           if isinstance(rec.get("tags"), list) else []}
    f = _fields(rec)
    urls = rec.get("indexerUrls") if isinstance(rec.get("indexerUrls"), list) else []
    url, had_secret = clean_url(f["base_url"] or (urls[0] if urls else ""))
    tags = [tmap[t] for t in rec["tags"] if t in tmap]
    scope = prowlarr_sync.derive_scope(rec, tmap)
    proxy = next((proxies[t] for t in tags if t in proxies), None)
    pid = _int(rec.get("id"))
    return {
        "prowlarr_id": pid,
        "name": _text(rec.get("name")) or f"indexer-{pid}",
        "implementation": _text(rec.get("implementation"), 40),
        "definition": _text(rec.get("definitionName"), 60),
        "protocol": "torrent" if str(rec.get("protocol")).lower() == "torrent" else "usenet",
        "privacy": _text(rec.get("privacy"), 20).lower(),
        "enabled": bool(rec.get("enable")),
        "priority": _int(rec.get("priority"), 25),
        "url": url,
        "url_had_secret": had_secret,
        "api_path": f["api_path"] or "/api",
        "tags": tags,
        "scopes": scope["scopes"],
        "scope_source": scope["scope_source"],
        "library_relevant": scope["library_relevant"],
        "relevance_reason": scope["relevance_reason"],
        "categories": sorted({c for c, _ in prowlarr_sync.capability_categories(rec)})[:300],
        "settings": f["settings"],
        "auth_fields": f["auth_fields"],
        "captcha": f["captcha"] or bool(proxy and proxy["challenge"]),
        "proxy": proxy["name"] if proxy else None,
        "is_mso": prowlarr_sync.is_mso_indexer(rec),
        "stats": stats.get(pid, {}),
    }


def collect(reader: Reader) -> dict[str, Any]:
    """Lees de volledige inrichting. ``system/status``, ``tag`` en ``indexer`` zijn verplicht; de rest is optioneel
    (verschilt per Prowlarr-versie) en komt bij een fout in ``niet_beschikbaar``."""
    missing: list[str] = []

    def optional(path: str) -> Any:
        try:
            return reader.get(path)
        except ProwlarrUnavailable:
            missing.append(path)
            return []

    status = reader.get("system/status")
    tmap = prowlarr_sync.tag_map(_rows(reader.get("tag")))
    raw = _rows(reader.get("indexer"))
    proxies = {}
    proxy_view = []
    for p in _rows(optional("indexerproxy")):
        impl = _text(p.get("implementation"), 40)
        view = {"name": _text(p.get("name")), "implementation": impl, "challenge": "flaresolverr" in impl.lower(),
                "tags": [tmap[t] for t in p.get("tags") or [] if isinstance(t, int) and t in tmap]}
        proxy_view.append(view)
        proxies.update({t: view for t in view["tags"]})
    stats_doc = optional("indexerstats")
    stats = {_int(s.get("indexerId")): {
        "queries": _int(s.get("numberOfQueries")), "grabs": _int(s.get("numberOfGrabs")),
        "failed_queries": _int(s.get("numberOfFailedQueries")),
        "avg_response_ms": _int(s.get("averageResponseTime")),
    } for s in _rows(stats_doc.get("indexers") if isinstance(stats_doc, dict) else [])}
    failing = {_int(s.get("indexerId")) for s in _rows(optional("indexerstatus"))}
    indexers = []
    for r in raw:
        try:
            indexers.append(_indexer(r, tmap, proxies, stats))
        except (TypeError, ValueError, AttributeError):  # onvertrouwd antwoord met een onverwachte vorm
            missing.append(f"indexer {_int(r.get('id'))} (onleesbaar)")
    for i in indexers:
        i["failing_in_prowlarr"] = i["prowlarr_id"] in failing
    return {
        "version": _text(status.get("version") if isinstance(status, dict) else "", 40),
        "tags": sorted(tmap.values()),
        "indexers": indexers,
        # ``fields`` van een application bevat de API-sleutel van Sonarr/Radarr: die wordt niet gelezen.
        "applications": [{"name": _text(a.get("name")), "implementation": _text(a.get("implementation"), 40),
                          "sync_level": _text(a.get("syncLevel"), 20) or "onbekend"}
                         for a in _rows(optional("applications"))],
        "download_clients": [{"name": _text(d.get("name")), "implementation": _text(d.get("implementation"), 40),
                              "protocol": _text(d.get("protocol"), 20), "enabled": bool(d.get("enable")),
                              "priority": _int(d.get("priority"), 1)} for d in _rows(optional("downloadclient"))],
        "proxies": proxy_view,
        "niet_beschikbaar": missing,
    }


def syncing_applications(reader: Reader) -> list[str]:
    """Namen van *Applications* die nog naar Sonarr/Radarr synchroniseren (alleen lezen; stap 10)."""
    return [_text(a.get("name")) for a in _rows(reader.get("applications"))
            if str(a.get("syncLevel") or "").lower() != "disabled"]
