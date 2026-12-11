"""User-configured direct indexers (Newznab, Torznab, Spotweb) — config, rate limit/quota/backoff, health.

API keys live only in the vault (``indexer.<slug>.api_key``). Each indexer is also a row in the shared
``sources`` table (``direct:<slug>`` or ``spotweb:<slug>``) so scoring, recovery and costs see it.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from mso import jobs
from mso.db import get_db, jsonb
from mso.domain import outcomes
from mso.domain.release import NormalizedRelease
from mso.features.indexers.newznab_client import NewznabClient, newznab_cats_for
from mso.features.search import settings as S
from mso.features.search.models import SearchQuery, SourceError
from mso.security import check_url, limiter, redact
from mso.vault import get_vault

LOGGER = logging.getLogger(__name__)
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
KIND_PROTOCOL = {"newznab": "usenet", "spotweb": "usenet", "torznab": "torrent"}
KIND_SOURCE = {"newznab": "nzb_indexer", "spotweb": "spotweb", "torznab": "torrent_indexer"}
# ``kind`` blijft de protocolfamilie (newznab = usenet, torznab = torrent); ``adapter`` kiest de adapter van de engine.
ADAPTER_NAMES = ("newznab", "torznab", "spotweb", "rss", "http_json", "http_xml", "html", "definition")
MAPPED_ADAPTERS = ("http_json", "http_xml", "html")  # declaratief: vereisen een veldtoewijzing
# K8 (challenge/geblokkeerd) is nooit op te slaan; een nieuwe rij zonder klasse krijgt de strengste publieke klasse.
SAVE_CLASSES = ("K1", "K2", "K3", "K4", "K5", "K6", "K7")
DEFAULT_CLASS = "K1"


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]
    return s or "indexer"


def vault_name(slug: str) -> str:
    return f"indexer.{slug}.api_key"


def source_id(row: dict[str, Any]) -> str:
    return f"{'spotweb' if row['kind'] == 'spotweb' else 'direct'}:{row['slug']}"


def protocol_of(row: dict[str, Any]) -> str:
    return KIND_PROTOCOL[row["kind"]]


def list_rows(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM direct_indexers" + (" WHERE enabled" if enabled_only else "") + " ORDER BY label"
    return get_db().fetchall(sql)


def get_row(slug: str) -> dict[str, Any] | None:
    return get_db().fetchone("SELECT * FROM direct_indexers WHERE slug=%s", (slug,))


def public_view(row: dict[str, Any]) -> dict[str, Any]:
    caps = row.get("caps") or {}
    return {
        "slug": row["slug"],
        "source_id": source_id(row),
        "kind": row["kind"],
        "protocol": protocol_of(row),
        "label": row["label"],
        "url": row["url"],
        "api_path": row["api_path"],
        "enabled": row["enabled"],
        "scopes": list(row["scopes"] or []),
        "private": row["private"],
        "rate_per_min": row["rate_per_min"],
        "daily_quota": row["daily_quota"],
        "timeout_s": row["timeout_s"],
        "adapter": adapter_of(row),
        "definition_id": row.get("definition_id"),
        "mapping": mapping_of(row),
        "access_class": row.get("access_class") or DEFAULT_CLASS,
        "status": row["status"],
        "last_error": row["last_error"],
        "consecutive_failures": row["consecutive_failures"],
        "backoff_until": row["backoff_until"],
        "caps_checked_at": row["caps_checked_at"],
        "caps": {
            "server": caps.get("server"),
            "searching": caps.get("searching"),
            "limits": caps.get("limits"),
            "category_count": len(caps.get("categories") or []),
        },
        "api_key": get_vault().status(vault_name(row["slug"])),
        "queries_today": usage_today(source_id(row))["queries"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def sync_source(row: dict[str, Any]) -> None:
    outcomes.upsert_source(
        source_id(row),
        KIND_SOURCE[row["kind"]],
        row["label"],
        "direct",
        scopes=list(row["scopes"] or ["normal", "anime"]),
        private=bool(row["private"]),
        enabled=bool(row["enabled"]),
        meta={
            "direct_kind": row["kind"],
            "protocol": protocol_of(row),
            "slug": row["slug"],
            "untagged": False,
        },
    )


def adapter_of(row: dict[str, Any]) -> str:
    return row.get("adapter") or row["kind"]


def engine_only(row: dict[str, Any]) -> bool:
    """Een adapter zonder Newznab-vorm: de directe client (caps, t=search) kan zo'n bron niet bevragen."""
    return adapter_of(row) not in KIND_PROTOCOL


def legacy_client_ok(row: dict[str, Any]) -> bool:
    """Alleen een uitdrukkelijke K7-bron (eigen beheer, LAN toegestaan) met Newznab-vorm mag via de directe client.
    Die client kent de toegangsklasse niet: geen ``public_only``, geen poortlijst, geen vastgepind adres. Elke
    andere rij (K1-K6 of zonder klasse = K1) loopt via de engine (audit N5, R2-1)."""
    return row.get("access_class") == "K7" and not engine_only(row)


def mapping_of(row: dict[str, Any]) -> dict[str, Any] | None:
    # shortcut: de veldtoewijzing staat in ``caps.mapping`` (geen eigen kolom, dus geen migratie); geef haar een
    # eigen kolom bij de eerstvolgende schemawijziging van direct_indexers.
    return (row.get("caps") or {}).get("mapping")


def check_setup(values: dict[str, Any], existing: dict[str, Any] | None) -> dict[str, Any]:
    """Keurt ``access_class``, ``adapter``, ``definition_id`` en ``mapping`` tegen de rij zoals zij wordt. Geeft de
    (genormaliseerde) veldtoewijzing terug onder ``mapping`` als die is meegegeven. ``ValueError`` bij een weigering.
    Ook los te gebruiken voor een proef vóór het opslaan (de knop 'Testen'): er wordt niets opgeslagen."""
    if existing is not None and all(values.get(k) is None for k in
                                    ("kind", "access_class", "adapter", "definition_id", "mapping")):
        return {}  # een gewone wijziging (aan/uit, label, quotum) keurt de inrichting niet opnieuw
    merged = {**(existing or {}), **{k: v for k, v in values.items() if v is not None}}
    cls = values.get("access_class")
    if cls is not None and cls not in SAVE_CLASSES:
        raise ValueError("Toegangsklasse moet K1 t/m K7 zijn; K8 (geblokkeerd) wordt nooit opgeslagen")
    adapter = merged.get("adapter") or merged.get("kind")
    if adapter not in ADAPTER_NAMES:
        raise ValueError(f"Onbekende adapter: {adapter}")
    if adapter in KIND_PROTOCOL and adapter != merged.get("kind") and merged.get("adapter"):
        raise ValueError("Adapter en soort spreken elkaar tegen; laat de adapter leeg voor een Newznab-achtige bron")
    definition_id = merged.get("definition_id")
    if adapter == "definition":
        from mso.features.indexer_definitions import updater  # laat: het register kent de Update Manager niet

        if not definition_id or updater.MANAGER.definition_for(str(definition_id)) is None:
            raise ValueError("De adapter 'definition' vereist een definition_id met een actieve definitie")
    elif values.get("definition_id"):
        raise ValueError("definition_id hoort alleen bij de adapter 'definition'")
    out: dict[str, Any] = {}
    mapping = values.get("mapping") if values.get("mapping") is not None else mapping_of(existing or {})
    if adapter in MAPPED_ADAPTERS:
        from mso.features.indexer_engine.adapters import get_adapter  # laat: zie hierboven

        if not isinstance(mapping, dict):
            raise ValueError(f"De adapter '{adapter}' vereist een veldtoewijzing (mapping)")
        built = get_adapter(adapter, mapping=mapping, access_class=DEFAULT_CLASS)  # keurt paden en selectors
        if built.protocol != KIND_PROTOCOL[merged["kind"]]:
            raise ValueError("Het protocol van de veldtoewijzing past niet bij de soort (newznab = usenet, "
                             "torznab = torrent)")
        out["mapping"] = mapping
    elif values.get("mapping") is not None:
        raise ValueError("Een veldtoewijzing hoort alleen bij http_json, http_xml of html")
    return out


def validate_url(url: str) -> str:
    return check_url(url, purpose="indexer")


def save(
    values: dict[str, Any], *, slug: str | None = None, api_key: str | None = None, clear_key: bool = False,
    create_only: bool = False,
) -> dict[str, Any]:
    """Maak of wijzig de indexer ``slug``. Met ``create_only`` alleen nieuw aanmaken: een bestaande rij (van de
    beheerder of een ander proces) wordt dan nooit overschreven (``ValueError``)."""
    db = get_db()
    if slug is None:
        raise ValueError("slug vereist")
    cols = [
        "kind",
        "label",
        "url",
        "api_path",
        "enabled",
        "scopes",
        "private",
        "rate_per_min",
        "daily_quota",
        "timeout_s",
        "access_class",
        "adapter",
        "definition_id",
    ]
    existing = get_row(slug)
    if create_only and existing is not None:
        raise ValueError(f"er bestaat al een indexer '{slug}'; die wordt niet overschreven")
    engine = check_setup(values, existing)
    if existing is None:
        data = {c: values[c] for c in cols if c in values and values[c] is not None}
        data.setdefault("access_class", DEFAULT_CLASS)  # nooit de kolomstandaard K7 (audit N5, B2)
        if engine:
            data["caps"] = jsonb(engine)
        names = ["slug", *data]
        db.execute(
            f"INSERT INTO direct_indexers({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            [slug, *data.values()],
        )
    else:
        data = {c: values[c] for c in cols if c in values and values[c] is not None}
        if data:
            sets = ", ".join(f"{c}=%s" for c in data)
            db.execute(
                f"UPDATE direct_indexers SET {sets}, updated_at=now() WHERE slug=%s", [*data.values(), slug]
            )
        if engine or any(c in data for c in ("url", "api_path", "kind", "adapter")):
            keep = engine or ({"mapping": mapping_of(existing)} if mapping_of(existing) else {})
            db.execute(
                "UPDATE direct_indexers SET caps=%s, caps_checked_at=NULL, status='unknown', "
                "consecutive_failures=0, backoff_until=NULL WHERE slug=%s",
                (jsonb(keep), slug),
            )
    if api_key:
        get_vault().set(vault_name(slug), api_key)
    elif clear_key:
        get_vault().set(vault_name(slug), None)
    row = get_row(slug)
    assert row is not None
    sync_source(row)
    return row


def delete(slug: str) -> bool:
    row = get_row(slug)
    if row is None:
        return False
    db = get_db()
    with db.tx() as conn:  # geen verouderde direct_slug bij een catalogusregel achterlaten
        conn.execute("DELETE FROM direct_indexers WHERE slug=%s", (slug,))
        conn.execute("UPDATE discovery_state SET direct_slug=NULL, updated_at=clock_timestamp() "
                     "WHERE direct_slug=%s", (slug,))
    get_vault().set(vault_name(slug), None)
    db.execute(
        "UPDATE sources SET enabled=false, meta = meta || '{\"removed\": true}'::jsonb, updated_at=now() "
        "WHERE id=%s",
        (source_id(row),),
    )
    return True


# ------------------------------------------------------------------ usage, rate limit, backoff
def usage_today(sid: str) -> dict[str, int]:
    row = get_db().fetchone(
        "SELECT queries, grabs FROM indexer_usage WHERE source_id=%s AND day=CURRENT_DATE", (sid,)
    )
    return {"queries": int(row["queries"]) if row else 0, "grabs": int(row["grabs"]) if row else 0}


def count_usage(sid: str, *, queries: int = 0, grabs: int = 0) -> None:
    get_db().execute(
        "INSERT INTO indexer_usage(source_id,day,queries,grabs) VALUES (%s,CURRENT_DATE,%s,%s) "
        "ON CONFLICT (source_id,day) DO UPDATE SET queries=indexer_usage.queries+EXCLUDED.queries, "
        "grabs=indexer_usage.grabs+EXCLUDED.grabs",
        (sid, queries, grabs),
    )


def check_limits(row: dict[str, Any]) -> None:
    """Raise SourceError('backoff'|'rate_limited') when this indexer must not be queried now."""
    if row.get("backoff_until") and row["backoff_until"] > datetime.now(UTC):
        raise SourceError(
            "backoff",
            f"Wacht na {row['consecutive_failures']} fout(en) tot "
            f"{row['backoff_until'].astimezone(UTC):%H:%M} UTC",
        )
    sid = source_id(row)
    if row["daily_quota"] and usage_today(sid)["queries"] >= row["daily_quota"]:
        raise SourceError("rate_limited", f"Dagquotum van {row['daily_quota']} verzoeken bereikt")
    ok, wait = limiter.hit("indexer", sid, int(row["rate_per_min"]), 60)
    if not ok:
        raise SourceError(
            "rate_limited", f"Limiet {row['rate_per_min']}/min bereikt; over {int(wait) + 1} s weer"
        )


def record_success(row: dict[str, Any]) -> None:
    if row["consecutive_failures"] or row["status"] != "healthy":
        get_db().execute(
            "UPDATE direct_indexers SET status='healthy', consecutive_failures=0, backoff_until=NULL, "
            "last_error=NULL WHERE slug=%s",
            (row["slug"],),
        )


def record_failure(row: dict[str, Any], status: str, message: str) -> None:
    """Exponential backoff on infrastructure failures (not on query-specific category errors)."""
    if status in ("category_error", "rate_limited", "backoff"):
        return
    n = int(row["consecutive_failures"]) + 1
    cap = int(S.get("indexers.backoff_max_min", 360))
    minutes = min(cap, 2 ** (n - 1)) if n >= 2 else 0
    until = datetime.now(UTC) + timedelta(minutes=minutes) if minutes else None
    new_status = (
        "auth_failed" if status == "auth_error" else ("offline" if status == "timeout" else "degraded")
    )
    get_db().execute(
        "UPDATE direct_indexers SET status=%s, consecutive_failures=%s, backoff_until=%s, "
        "last_error=%s WHERE slug=%s",
        (new_status, n, until, redact(message)[:500], row["slug"]),
    )


# ------------------------------------------------------------------ client / search
def client_for(
    row: dict[str, Any],
    *,
    trace_header: str | None = None,
    api_key: str | None = None,
    timeout: float | None = None,
) -> NewznabClient:
    if row.get("access_class") != "K7":  # fail-closed: geen enkel pad zet een publieke bron op deze client
        raise ValueError("De directe client is alleen voor klasse K7; elke andere bron loopt via de engine")
    key = api_key if api_key is not None else get_vault().get(vault_name(row["slug"]))
    return NewznabClient(
        row["url"],
        row["api_path"],
        key,
        protocol=protocol_of(row),
        source_id=source_id(row),
        origin="direct",
        timeout=timeout or float(row["timeout_s"]),
        private=bool(row["private"]),
        trace_header=trace_header,
    )


def ensure_caps(row: dict[str, Any], client: NewznabClient | None = None) -> dict[str, Any]:
    caps = row.get("caps") or {}
    fresh = row.get("caps_checked_at") and row["caps_checked_at"] > datetime.now(UTC) - timedelta(hours=24)
    if caps and fresh:
        return caps
    try:
        caps = (client or client_for(row)).caps()[0] if legacy_client_ok(row) else _engine_caps(row)
    except SourceError:
        return caps  # search anyway with spec defaults; the search itself will classify the failure
    store_caps(row, caps)
    return caps


def store_caps(row: dict[str, Any], caps: dict[str, Any]) -> None:
    """Bewaar opgehaalde capabilities; een veldtoewijzing in ``caps.mapping`` blijft staan."""
    mapping = mapping_of(row)
    get_db().execute(
        "UPDATE direct_indexers SET caps=%s, caps_checked_at=now() WHERE slug=%s",
        (jsonb({**caps, "mapping": mapping} if mapping else caps), row["slug"]),
    )


def search(
    row: dict[str, Any],
    query: SearchQuery,
    *,
    trace_header: str | None,
    limit: int,
    timeout: float | None = None,
) -> list[NormalizedRelease]:
    if not legacy_client_ok(row):
        return _engine_search(row, query, trace_header, limit)
    check_limits(row)
    client = client_for(row, trace_header=trace_header, timeout=timeout)
    caps = ensure_caps(row, client)
    cats = query.newznab_cats or newznab_cats_for(query.media_category, caps)
    sid = source_id(row)
    count_usage(sid, queries=1)
    try:
        items, _ = client.search(query, cats=cats, caps=caps, limit=limit, offset=0)
    except SourceError as exc:
        record_failure(row, exc.status, exc.message)
        raise
    record_success(row)
    if row["kind"] == "spotweb":
        for r in items:
            r.origin = "spotweb"
    return items


def test(row: dict[str, Any], *, api_key: str | None = None) -> dict[str, Any]:
    """Caps + a small search: version, capabilities and whether search answers (never 'empty' as failure)."""
    try:
        validate_url(row["url"])
    except ValueError as exc:
        return {"ok": False, "status": "offline", "message": str(exc)}
    if not legacy_client_ok(row):
        return _engine_test(row, api_key)
    client = client_for(row, api_key=api_key, timeout=min(float(row.get("timeout_s") or 15), 20))
    try:
        caps, latency = client.caps()
    except SourceError as exc:
        status = {"auth_error": "auth_failed", "timeout": "offline"}.get(exc.status, "degraded")
        return {"ok": False, "status": status, "message": exc.message, "error_status": exc.status}
    searching = caps.get("searching") or {}
    probe: dict[str, Any] = {}
    try:
        items = client.rss(cats=None, limit=5)
        probe = {"ok": True, "count": len(items)}
    except SourceError as exc:
        probe = {"ok": False, "status": exc.status, "message": exc.message}
    server = caps.get("server") or {}
    msg = (
        f"{server.get('title') or row.get('label') or 'Indexer'}"
        f"{' ' + server['version'] if server.get('version') else ''} · "
        f"{len(caps.get('categories') or [])} hoofdcategorieën · zoeken: "
        + ", ".join(k for k, v in searching.items() if v.get("available"))
    )
    if not probe.get("ok"):
        msg += f" · testzoekopdracht mislukt: {probe.get('message')}"
    return {
        "ok": bool(probe.get("ok")),
        "status": "healthy" if probe.get("ok") else "degraded",
        "message": msg,
        "latency_ms": latency,
        "version": server.get("version"),
        "capabilities": {
            "searching": searching,
            "limits": caps.get("limits"),
            "categories": [c.get("id") for c in caps.get("categories") or []],
            "probe": probe,
        },
        "caps": caps,
    }


_ENGINE_STATUS = {"ok": "healthy", "auth_error": "auth_failed", "timeout": "offline"}


def _engine_test(row: dict[str, Any], api_key: str | None = None) -> dict[str, Any]:
    """Proef via de engine: voor een adapter zonder Newznab-vorm en voor elke bron met een andere klasse dan K7.
    ``api_key`` is de nog niet opgeslagen sleutel uit het venster."""
    from mso.features.indexer_engine import health  # laat: de engine leest dit register niet bij het laden

    name, result = health.check_row(row, api_key)
    ok = result.status == "ok"
    return {"ok": ok, "status": _ENGINE_STATUS.get(result.status, "degraded"),
            "message": f"{name}: {result.message}", "latency_ms": result.latency_ms,
            **({} if ok else {"error_status": result.status})}


def _engine_caps(row: dict[str, Any]) -> dict[str, Any]:
    """Het caps-document via de eigen adapter (``ctx.fetch``: adresbeleid naar klasse, vastgepind adres)."""
    from mso.features.indexer_engine import health
    from mso.features.indexer_engine.errors import EngineError

    adapter, ctx = health.bind(row)
    if not hasattr(adapter, "caps_document"):
        raise SourceError("error", "Deze adapter kent geen caps-document")
    try:
        return dict(adapter.caps_document(ctx))
    except EngineError as exc:
        raise SourceError(exc.status, exc.error.message) from None


def _engine_search(row: dict[str, Any], query: SearchQuery, trace_header: str | None,
                   limit: int) -> list[NormalizedRelease]:
    """Het directe zoekpad voor een bron die niet op de directe client mag: dezelfde vraag via de engine."""
    from mso.features.search import native, origin  # laat: ``native`` leest dit register

    if native.is_listing(query):
        return native.listing(row, query, limit)
    outcome = native.search(query, origin.parse_header(trace_header) or origin.Trace(), [row], feed=False,
                            limit=limit)
    for rep in native.reports(outcome):
        if rep.status not in ("ok", "empty"):
            raise SourceError(rep.status, rep.message)
    return list(outcome.items)


# ------------------------------------------------------------------ periodic health check
@jobs.handler("indexers.health")
def health_job(ctx: jobs.JobContext) -> dict[str, Any]:
    results: dict[str, str] = {}
    interval = timedelta(minutes=int(S.get("indexers.health_interval_min", 15)))
    cutoff = datetime.now(UTC) - interval + timedelta(seconds=30)
    rows = [
        r
        for r in list_rows(enabled_only=True)
        if ctx.payload.get("force") or not r["caps_checked_at"] or r["caps_checked_at"] < cutoff
    ]
    for i, row in enumerate(rows):
        sid = source_id(row)
        try:
            if not legacy_client_ok(row):  # publieke klasse of geen Newznab-vorm: de eigen adapter doet de proef
                res = _engine_test(row)
                if not res["ok"]:
                    raise SourceError(res["error_status"], res["message"])
                caps, latency = {k: v for k, v in (row.get("caps") or {}).items() if k != "mapping"}, \
                    res["latency_ms"] or 0
            else:
                caps, latency = client_for(row).caps()
        except SourceError as exc:
            record_failure(row, exc.status, exc.message)
            outcomes.observe(sid, "health.ok", 0.0, {"status": exc.status})
            results[sid] = exc.status
        else:
            store_caps(row, caps)
            record_success(row)
            outcomes.observe(sid, "health.ok", 1.0)
            outcomes.observe(sid, "health.latency_ms", float(latency))
            results[sid] = "ok"
        ctx.progress((i + 1) / max(1, len(rows)), f"{i + 1}/{len(rows)} indexers gecontroleerd")
    return {"checked": len(rows), "results": results}


def _health_enabled() -> bool:
    try:
        return bool(get_db().scalar("SELECT count(*) FROM direct_indexers WHERE enabled"))
    except Exception:
        return False


jobs.every("indexers.health", 300, enabled=_health_enabled)  # per-indexer interval: setting
