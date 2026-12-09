"""Gezondheidscontrole per indexer (architectuur §4.1 Health): een lichte proef zonder bijwerking, met de
uitslag in de vaste foutklassen. Het inplannen als taak (elke 15 minuten, gespreid) is aansluitwerk van golf 2."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from mso.features.indexer_engine.contract import ADAPTERS, Adapter, AdapterContext, HealthResult, IndexerConfig
from mso.features.indexer_engine.errors import STATUSES, EngineError, classify
from mso.features.indexer_engine.ratelimit import RateSpec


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


def context_for(row: dict[str, Any]) -> AdapterContext:
    """Context voor een bestaande rij uit ``direct_indexers``. Die adressen zijn door een beheerder ingevoerd
    en vallen daarom onder het bestaande adresbeleid (LAN toegestaan), gelijk aan klasse K7."""
    source = f"{'spotweb' if row['kind'] == 'spotweb' else 'direct'}:{row['slug']}"
    return AdapterContext(source, IndexerConfig(row["slug"], row["url"].rstrip("/")), access_class="K7",
                          limits=RateSpec(per_minute=row["rate_per_min"], daily_quota=row["daily_quota"]))


def check_row(row: dict[str, Any]) -> tuple[str, HealthResult]:
    """Geeft ``(adapternaam of "probe", uitslag)``."""
    ctx = context_for(row)
    cls = ADAPTERS.get(row["kind"])
    if cls is None:
        return "probe", probe(ctx)
    return cls.name, check(cls(), ctx)
