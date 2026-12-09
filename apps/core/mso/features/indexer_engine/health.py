"""Gezondheidscontrole per indexer (architectuur §4.1 Health): een lichte proef zonder bijwerking, met de
uitslag in de vaste foutklassen. ``bind`` is de ene plek waar een rij uit ``direct_indexers`` een adapter en een
context krijgt; de zoekdienst gebruikt dezelfde binding."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from mso.features.indexer_engine.contract import (
    ADAPTERS,
    Adapter,
    AdapterContext,
    HealthResult,
    IndexerConfig,
    _vault_secret,
)
from mso.features.indexer_engine.errors import STATUSES, EngineError, classify
from mso.features.indexer_engine.ratelimit import RateSpec

KEY_OPTIONAL = ("newznab", "torznab", "spotweb")  # soorten die ook zonder sleutel bestaan
MISSING_CLASS = "K1"  # ontbrekende toegangsklasse = strengste publieke klasse (public_only), nooit K7


def check(adapter: Adapter, ctx: AdapterContext, clock: Callable[[], float] = time.monotonic) -> HealthResult:
    """Draai ``adapter.health`` en vang elke fout af als klasse. Een fout die ``ctx.fetch`` niet al telde
    (bijv. een foutcode in een goed ontvangen antwoord) wordt hier aan de stroomonderbreker gemeld."""
    start = clock()
    try:
        result = adapter.health(ctx)
        if result.status not in STATUSES:
            result = HealthResult("error", "Adapter gaf een onbekende uitslag")
    except Exception as exc:  # een adapter mag de engine nooit laten vallen
        err = adapter.classify(exc) if not isinstance(exc, EngineError) else exc.error
        if not getattr(exc, "recorded", False):
            ctx.breakers.record(ctx.source_id, err.status, err.retry_after_s)
        result = HealthResult(err.status, err.message)
    latency = result.latency_ms if result.latency_ms is not None else round((clock() - start) * 1000)
    return HealthResult(result.status, result.message, latency)


def probe(ctx: AdapterContext, clock: Callable[[], float] = time.monotonic) -> HealthResult:
    """Bereikbaarheid zonder adapter en zonder geheimen: één GET op het basisadres. Elk antwoord onder de 500
    telt als bereikbaar; of de sleutel klopt, kan alleen een adapter vaststellen."""
    start = clock()
    try:
        result = ctx.fetch(ctx.config.url, raise_for_status=False)
    except EngineError as exc:
        return HealthResult(exc.status, exc.error.message, round((clock() - start) * 1000))
    err = classify(result)
    status = err.status if err.status in ("challenge_required", "unavailable", "timeout") else "ok"
    message = err.message if status != "ok" else "Bereikbaar; alleen de verbinding is beproefd"
    return HealthResult(status, message, round((clock() - start) * 1000))


def context_for(row: dict[str, Any], api_key: str | None = None) -> AdapterContext:
    """Context voor een rij uit ``direct_indexers``. Een rij zonder toegangsklasse krijgt de strengste publieke
    klasse (K1: alleen publieke adressen), nooit stilzwijgend K7 (audit N5, B2). LAN-toegang vraagt een rij die
    uitdrukkelijk K7 draagt. ``api_key`` is een nog niet opgeslagen sleutel (proef uit het venster): die vervangt
    de kluis voor deze ene context; een lege waarde betekent zonder sleutel."""
    secret = _vault_secret if api_key is None else (lambda _name: api_key or None)
    source = f"{'spotweb' if row['kind'] == 'spotweb' else 'direct'}:{row['slug']}"
    options = {k: row[k] for k in ("api_path", "definition_id") if row.get(k)}
    # een Newznab-achtige bron zonder opgeslagen sleutel wordt zonder sleutel bevraagd (open indexer), net als de
    # directe client deed; weigert de bron dat, dan meldt zij zelf de inlogfout
    kind = row.get("auth_kind") if api_key is None else "api_key"
    if (row.get("adapter") or row["kind"]) in KEY_OPTIONAL and (kind == "none" or (
            kind == "api_key" and not secret(f"indexer.{row['slug']}.api_key"))):
        options["auth"] = "none"
    return AdapterContext(source, IndexerConfig(row["slug"], row["url"].rstrip("/"), options),
                          access_class=row.get("access_class") or MISSING_CLASS,
                          limits=RateSpec(per_minute=row["rate_per_min"], daily_quota=row["daily_quota"]),
                          **({} if api_key is None else {"secret_source": secret}))


def bind(row: dict[str, Any], api_key: str | None = None) -> tuple[Adapter | None, AdapterContext]:
    """``(adapter of None, context)``. De adapter volgt uit de kolom ``adapter`` en anders uit de bestaande soort
    in ``kind``; ``None`` = geen aangemelde adapter of een adapter die zo niet in te richten is."""
    ctx = context_for(row, api_key)
    cls = ADAPTERS.get(row.get("adapter") or row["kind"])
    if cls is None:
        return None, ctx
    mapping = (row.get("caps") or {}).get("mapping")  # veldtoewijzing van http_json, http_xml en html
    extra = {"mapping": mapping} if mapping else {}
    try:
        try:
            return cls(access_class=ctx.access_class, private=row.get("private"), **extra), ctx  # type: ignore[call-arg]
        except TypeError:  # adapter zonder die inrichting (bijv. ``definition``)
            return cls(), ctx
    except ValueError:
        return None, ctx


def check_row(row: dict[str, Any], api_key: str | None = None) -> tuple[str, HealthResult]:
    """Geeft ``(adapternaam of "probe", uitslag)``."""
    adapter, ctx = bind(row) if api_key is None else bind(row, api_key)
    if adapter is None:
        return "probe", probe(ctx)
    return adapter.name, check(adapter, ctx)
