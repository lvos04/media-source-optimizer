"""Routes onder ``/api/v1/indexer-autopilot`` en de periodieke cyclus. Lezen voor een kijker; een cyclus en een
handmatige keuze voor een operator; instellingen, terugdraaien en inbox-besluiten alleen voor een beheerder.
Machine-sleutels komen hier niet binnen: de routes staan niet in de vaste leeslijst van ``machine_keys``."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from mso import jobs
from mso import settings_registry as sr
from mso.audit import audit
from mso.auth import Principal, require
from mso.features.indexer_autopilot import settings
from mso.features.indexer_autopilot.engine import Autopilot
from mso.features.indexer_autopilot.ports import LivePorts
from mso.features.indexer_autopilot.store import DbStore
from mso.security import limiter

# shortcut: buiten de OpenAPI-export gehouden, want dat ene gedeelde bestand is niet van dit spoor; zet dit aan en
# genereer de export opnieuw zodra de sporen na elkaar gemerged worden (checklist §4.3).
router = APIRouter(prefix="/api/v1/indexer-autopilot", tags=["indexer-autopilot"], include_in_schema=False)
JOB = "indexer_autopilot.cycle"
AUTOPILOT = Autopilot(DbStore(), LivePorts())
Modus = Literal["alleen_lezen", "advies", "automatisch_veilig", "toestemming_nodig"]


class SettingsBody(BaseModel, extra="forbid"):
    auto_manage_indexers: bool | None = None
    auto_manage_free_indexers: bool | None = None
    mode: Modus | None = None
    min_samples: int | None = None
    window_h: int | None = None
    transient_ratio_pct: int | None = None
    permanent_after_h: int | None = None
    cooldown_min: int | None = None
    max_changes_per_window: int | None = None
    retest_interval_min: int | None = None
    recover_ok: int | None = None
    quota_guard_pct: int | None = None
    unsafe_max_pct: int | None = None
    experiment_eval_h: int | None = None
    experiment_min_drop_pct: int | None = None


class CycleBody(BaseModel):
    dry_run: bool = True


class ReasonBody(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


class DecideBody(BaseModel):
    decision: Literal["approve", "dismiss", "snooze"]
    snooze_hours: int = Field(24, ge=1, le=720)
    secret: str | None = Field(None, min_length=1, max_length=4000)  # sleutel van een eigen account; nooit gelogd


class OverrideBody(BaseModel):
    locked: bool
    reason: str = Field("", max_length=300)


@router.get("/status")
def status(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return AUTOPILOT.status()


@router.post("/settings")
def put_settings(body: SettingsBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    values = {settings.PREFIX + k: v for k, v in body.model_dump(exclude_none=True).items()}
    changes = sr.put(values, p.actor)  # het register keurt type en grenzen en weigert met 422
    if changes:
        audit(p.actor, "indexer_autopilot.settings", "Instellingen van het indexeronderhoud gewijzigd",
              detail={k.removeprefix(settings.PREFIX): {"van": old, "naar": new} for k, (old, new) in changes.items()})
    return AUTOPILOT.status()


@router.post("/run-cycle")
def run_cycle(body: CycleBody | None = None, p: Principal = Depends(require("operator"))) -> dict[str, Any]:
    ok, wait = limiter.hit("indexer_autopilot.cycle", p.actor, 6, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel cycli; wacht {int(wait) + 1} s")
    return AUTOPILOT.run_cycle(p.actor, dry_run=body is None or body.dry_run, trigger="handmatig")


@router.get("/actions")
def actions(limit: int = Query(50, ge=1, le=500), _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    items = AUTOPILOT.store.actions(limit)
    return {"items": items, "count": len(items)}


@router.post("/actions/{action_id}/rollback")
def rollback(action_id: int, body: ReasonBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return AUTOPILOT.rollback(action_id, p.actor, body.reason)


@router.get("/inbox")
def inbox(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return AUTOPILOT.inbox()


@router.post("/inbox/{item_id}/decide")
def decide(item_id: str, body: DecideBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return AUTOPILOT.decide_inbox(item_id, body.decision, p.actor, snooze_hours=body.snooze_hours,
                                  secret=body.secret)


@router.post("/overrides/{indexer_slug}")
def override(indexer_slug: str, body: OverrideBody, p: Principal = Depends(require("operator"))) -> dict[str, Any]:
    if not indexer_slug or len(indexer_slug) > 40:
        raise HTTPException(422, detail="Ongeldige indexernaam")
    return AUTOPILOT.set_override(indexer_slug, body.locked, body.reason, p.actor)


# ------------------------------------------------------------------ periodieke taak
@jobs.handler(JOB)
def run_job(ctx: jobs.JobContext) -> dict[str, Any]:
    out = AUTOPILOT.run_cycle("systeem", trigger=str(ctx.payload.get("trigger") or "periodiek"))
    return {k: out[k] for k in ("effective_mode", "indexers", "counts")}


def _due() -> bool:
    """Alleen met de hoofdschakelaar aan; de cyclus zelf bewaakt alleen-lezen, pauze en noodrem."""
    try:
        return bool(sr.get(settings.PREFIX + "auto_manage_indexers"))
    except Exception:
        return False


jobs.every(JOB, 900, {"trigger": "periodiek"}, enabled=_due)
