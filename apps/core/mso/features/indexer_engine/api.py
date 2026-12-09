"""Routes van de engine onder ``/api/v1/indexer-engine`` (bestaande aanmelding, rollen, CSRF en audit).

Viewer leest, operator test, beheerder wijzigt. GET wijzigt niets. De routes staan nog niet in de
OpenAPI-export: dat bestand wordt in golf 2 door één schrijver bijgewerkt (checklist §4.3)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from mso.audit import audit
from mso.auth import Principal, require
from mso.db import get_db
from mso.features.indexer_engine import health
from mso.features.indexer_engine.breaker import BREAKERS
from mso.features.indexer_engine.contract import ACCESS_CLASSES, ADAPTERS, AUTH_KINDS
from mso.features.indexer_engine.errors import FAILURE_STATUSES, OWNER_STATUSES, STATUSES
from mso.features.indexer_engine.fetch import LIMITS, MAX_REDIRECTS
from mso.features.indexer_engine.ratelimit import LIMITER
from mso.security import limiter

router = APIRouter(prefix="/api/v1/indexer-engine", tags=["indexer-engine"], include_in_schema=False)
HEALTH_PER_MIN = 10  # dure route: eigen limiet per persoon


@router.get("")
def status(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return {
        "adapters": sorted(ADAPTERS),
        "statuses": list(STATUSES),
        "failure_statuses": sorted(FAILURE_STATUSES),
        "owner_statuses": sorted(OWNER_STATUSES),
        "auth_kinds": list(AUTH_KINDS),
        "access_classes": list(ACCESS_CLASSES),
        "limits": {"max_bytes": dict(LIMITS), "max_redirects": MAX_REDIRECTS},
        "breakers": BREAKERS.snapshot(),
        "usage": LIMITER.usage(),
    }


@router.post("/health/{slug}")
def test_health(slug: str, principal: Principal = Depends(require("operator"))) -> dict[str, Any]:
    ok, wait = limiter.hit("indexer_engine.health", principal.actor, HEALTH_PER_MIN, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel gezondheidstests; wacht {int(wait) + 1} s")
    row = get_db().fetchone(
        "SELECT slug, kind, url, rate_per_min, daily_quota FROM direct_indexers WHERE slug=%s", (slug,))
    if row is None:
        raise HTTPException(404, detail="Indexer niet gevonden")
    adapter, result = health.check_row(row)
    audit(principal.actor, "indexer_engine.health", f"Gezondheidstest van indexer {slug}: {result.status}",
          target=f"indexer:{slug}", detail={"adapter": adapter, **result.as_dict()})
    return {"slug": slug, "adapter": adapter, **result.as_dict()}


@router.post("/breakers/{source_id}/reset")
def reset_breaker(source_id: str, principal: Principal = Depends(require("admin"))) -> dict[str, Any]:
    if not BREAKERS.reset(source_id):
        raise HTTPException(404, detail="Geen stroomonderbreker voor deze bron")
    audit(principal.actor, "indexer_engine.breaker_reset", "Stroomonderbreker teruggezet", target=source_id)
    return {"source_id": source_id, "state": "closed"}
