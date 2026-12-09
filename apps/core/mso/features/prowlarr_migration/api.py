"""Prowlarr-overstap onder ``/api/v1/prowlarr-migration``: alle dertien stappen, de preview, de sleutelinvoer en de
terugval. Alles alleen voor een beheerder (architectuur §14, dreigingsmodel §4.15); elke handeling is een auditregel
en geen GET wijzigt iets. Machine-sleutels komen hier niet binnen."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from mso.auth import Principal, require
from mso.connectors import base as cb
from mso.db import get_db
from mso.features.prowlarr_migration import plan, rollback, steps
from mso.security import limiter

# shortcut: buiten de OpenAPI-export gehouden, want dat ene gedeelde bestand is niet van dit spoor; zet dit aan en
# genereer de export opnieuw zodra de sporen na elkaar gemerged worden (checklist §4.3).
router = APIRouter(prefix="/api/v1/prowlarr-migration", tags=["prowlarr-overstap"], include_in_schema=False)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartBody(Strict):
    url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, min_length=1, max_length=200)


class Query(Strict):
    q: str = Field(default="", max_length=100)
    category: Literal["movies", "tv", "tv-anime"]


class StepBody(Strict):
    queries: list[Query] | None = Field(default=None, max_length=10)   # stap 6
    approve: bool = False                                              # stap 7: uitdrukkelijke goedkeuring
    accept_gaps: bool = False                                          # stap 7
    prowlarr_stopped: bool = False                                     # stap 10, als Prowlarr al uit staat
    finish_observation: bool = False                                   # stap 12: observatie inkorten


class SecretBody(Strict):
    value: str = Field(min_length=1, max_length=4000)


class RollbackBody(Strict):
    reason: str = Field(min_length=1, max_length=300)
    keep_indexers: bool = False


def _limit(p: Principal) -> None:
    ok, wait = limiter.hit("prowlarr_migration", p.actor, 30, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel migratiehandelingen; wacht {int(wait) + 1} s")


@router.get("")
def status(_: Principal = Depends(require("admin"))) -> dict[str, Any]:
    """Zonder Prowlarr is er niets te doen: ``nodig`` is dan onwaar en MSO werkt volledig."""
    db = get_db()
    run = steps.active(db) or db.fetchone("SELECT * FROM prowlarr_migrations ORDER BY id DESC LIMIT 1")
    try:
        cb.load_config("prowlarr", require_enabled=False)
        coupled = True
    except cb.ConnectorNotConfigured:
        coupled = False
    return {"nodig": coupled or bool(run and run["status"] == "bezig"), "prowlarr_gekoppeld": coupled,
            "uitleg": None if coupled else steps.NOT_NEEDED, "migratie": steps.view(run) if run else None,
            "stappen": [{"n": i, "titel": t, "schrijft": w, "omkeren": u}
                        for i, (t, w, u) in enumerate(steps.STEP_INFO, 1)],
            "handleiding_applicaties": plan.GUIDE_APPLICATIONS, "prowlarr": plan.NOTES["prowlarr"]}


@router.post("/start")
def start(body: StartBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    _limit(p)
    return steps.view(steps.start(body.url, body.api_key, p.actor))


@router.get("/{run_id}")
def show(run_id: int, _: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return steps.view(steps.get(run_id))


@router.get("/{run_id}/preview")
def preview(run_id: int, _: Principal = Depends(require("admin"))) -> dict[str, Any]:
    run = steps.get(run_id)
    if not run["plan"]:
        raise HTTPException(409, detail="Er is nog geen plan; voer eerst stap 3 uit")
    return {**plan.preview(run["inventory"], run["plan"]),
            "afwijkingen": run["shadow"].get("afwijkingen"), "schaduw": run["shadow"].get("rapport")}


@router.post("/{run_id}/steps/{n}")
def step(run_id: int, n: int, body: StepBody | None = None,
         p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    _limit(p)
    return steps.run_step(run_id, n, (body or StepBody()).model_dump(), p.actor)


@router.post("/{run_id}/indexers/{prowlarr_id}/secret")
def set_secret(run_id: int, prowlarr_id: int, body: SecretBody,
               p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    _limit(p)
    return steps.set_secret(run_id, prowlarr_id, body.value, p.actor)


@router.post("/{run_id}/rollback")
def roll_back(run_id: int, body: RollbackBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    _limit(p)
    return rollback.full(run_id, p.actor, reason=body.reason, keep_indexers=body.keep_indexers)
