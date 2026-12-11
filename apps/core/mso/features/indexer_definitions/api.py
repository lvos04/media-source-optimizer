"""Routes onder ``/api/v1/definitions`` (architectuur §14): een kijker leest, een operator keurt een definitie
droog, een beheerder levert een ronde aan, geeft vrij uit quarantaine, zet een stap of draait terug.

De routes staan nog niet in de OpenAPI-export: dat gedeelde bestand wordt in golf 2 door één schrijver bijgewerkt
(checklist §4.3). Machine-sleutels komen hier niet binnen."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from mso import jobs, state
from mso.auth import Principal, require
from mso.features.indexer_definitions import interpreter, parser, updater
from mso.features.indexer_engine.adapters import definition as _adapter  # noqa: F401 - meldt de adapter aan
from mso.security import limiter

router = APIRouter(prefix="/api/v1/definitions", tags=["definities"], include_in_schema=False)
JOB = "definitions.update"
CHECK_EVERY_H = 24
_SHA = r"^[0-9a-fA-F]{64}$"


class ValidateBody(BaseModel):
    content: str = Field(min_length=1, max_length=parser.MAX_BYTES)


class RoundBody(BaseModel):
    """Een beheerder levert overzicht en bestanden zelf aan; MSO haalt hiervoor niets van internet."""

    register: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    manifest: str = Field(min_length=2, max_length=updater.MAX_MANIFEST)
    sha256: str = Field(pattern=_SHA)
    files: dict[str, str] = Field(default_factory=dict, max_length=updater.MAX_ENTRIES)


class InstallBody(BaseModel):
    """Eén definitie (YAML) die een beheerder zelf aanlevert; zij loopt door de normale, veilige ronde."""

    content: str = Field(min_length=1, max_length=parser.MAX_BYTES)
    register: str = Field("beheerder", pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    activate: bool = True


class RegisterBody(BaseModel):
    url: str = Field(min_length=9, max_length=300)
    pin: str = Field("", pattern=r"^([0-9a-f]{64})?$")


class ReasonBody(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


def _guard(fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except LookupError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


# ------------------------------------------------------------------ lezen (kijker)
@router.get("")
def overview(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    items = updater.MANAGER.overview()
    return {"items": items, "count": len(items), "schema_version": parser.SCHEMA_VERSION,
            "budgets": {"definitie": parser.BUDGETS, "interpreter": interpreter.BUDGETS},
            "registers": {name: {k: v for k, v in reg.items() if k != "pin"} | {"pin_set": bool(reg.get("pin"))}
                          for name, reg in updater.MANAGER.registers().items()}}


@router.get("/{def_id}")
def detail(def_id: str, _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    record = updater.MANAGER.store.get(def_id)
    if record is None:
        raise HTTPException(404, detail="Definitie niet gevonden")
    return updater.MANAGER.view(record, content=True)


# ------------------------------------------------------------------ droog keuren (operator)
@router.post("/validate")
def validate(body: ValidateBody, p: Principal = Depends(require("operator"))) -> dict[str, Any]:
    """Keur een definitie zonder iets op te slaan of uit te voeren."""
    ok, wait = limiter.hit("definitions.validate", p.actor, 20, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel keuringen; wacht {int(wait) + 1} s")
    try:
        defn = parser.parse(body.content)
        updater.compat(defn)
    except parser.DefinitionRejected as exc:
        return {"valid": False, "reason": exc.reason, "message": str(exc)}
    except updater.EngineError as exc:
        return {"valid": False, "reason": "compatibiliteit", "message": exc.status}
    return {"valid": True, "id": defn.id, "sha256": defn.sha256, "hosts": sorted(defn.hosts),
            "response": defn.response, "fields": [f.name for f in defn.fields]}


# ------------------------------------------------------------------ handelingen (beheerder)
@router.post("/rounds")
def run_round(body: RoundBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    files = {key: value.encode() for key, value in body.files.items()}
    try:
        return updater.MANAGER.run_round(body.register, body.manifest.encode(), body.sha256,
                                         lambda entry: files[entry.id], trust="beheerder", actor=p.actor)
    except updater.RoundRejected as exc:
        raise HTTPException(422, detail={"reason": exc.reason, "message": str(exc)}) from exc


@router.post("/install")
def install(body: InstallBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    """Keur en installeer één definitie: ``parser.parse`` + ``compat``, SHA-256, een overzicht met het volgende
    volgnummer en de volgende versie, en ``run_round`` (quarantaine bij een verdachte wijziging, auditregels). Met
    ``activate`` gaat een goedgekeurde versie door naar ``actief``."""
    ok, wait = limiter.hit("definitions.install", p.actor, 20, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel installaties; wacht {int(wait) + 1} s")
    if body.register == "meegeleverd":
        raise HTTPException(422, detail="Het register 'meegeleverd' is alleen voor de definities van MSO zelf")
    if (updater.MANAGER.registers().get(body.register) or {}).get("url"):
        # een handmatige installatie zou het volgnummer en de ids van een register op afstand verstoren
        raise HTTPException(422, detail=f"Het register '{body.register}' wordt van afstand bijgewerkt; installeer "
                                        "hier alleen in een eigen register")
    try:
        return updater.MANAGER.install(body.content.encode(), register=body.register, activate=body.activate,
                                       actor=p.actor)
    except parser.DefinitionRejected as exc:
        raise HTTPException(422, detail={"reason": exc.reason, "message": str(exc)}) from exc
    except updater.EngineError as exc:
        raise HTTPException(422, detail={"reason": "compatibiliteit", "message": exc.status}) from exc
    except updater.RoundRejected as exc:
        raise HTTPException(422, detail={"reason": exc.reason, "message": str(exc)}) from exc
    except PermissionError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.put("/registers/{name}")
def set_register(name: str, body: RegisterBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    reg = _guard(updater.MANAGER.set_register, name, body.url, body.pin, p.actor)
    return {"register": name, "url": reg["url"], "pin_set": bool(reg.get("pin"))}


@router.post("/{def_id}/versions/{version}/release")
def release(def_id: str, version: int, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    out = _guard(updater.MANAGER.release, def_id, version, p.actor)
    return {"id": def_id, "version": version, "state": out["state"]}


@router.post("/{def_id}/versions/{version}/promote")
def promote(def_id: str, version: int, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    out = _guard(updater.MANAGER.promote, def_id, version, p.actor)
    return {"id": def_id, "version": version, "state": out["state"]}


@router.post("/{def_id}/rollback")
def rollback(def_id: str, body: ReasonBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return updater.MANAGER.view(_guard(updater.MANAGER.rollback, def_id, p.actor, body.reason))


# ------------------------------------------------------------------ periodieke taak
@jobs.handler(JOB)
def run_job(ctx: jobs.JobContext) -> dict[str, Any]:
    """Elk uur: gefaseerde uitrol en terugval; hooguit eens per dag de registers. Nooit tijdens pauze of een open
    noodrem. Ophalen en valideren mag in elke modus; activeren volgt de automatiseringsmodus (``advance``)."""
    if state.paused() or state.hold():
        return {"skipped": "pauze of noodrem"}
    manager = updater.MANAGER
    now = datetime.now(UTC)
    due = [name for name, reg in manager.registers().items() if reg.get("url") and (
        not reg.get("checked_at")
        or (now - datetime.fromisoformat(reg["checked_at"])).total_seconds() >= CHECK_EVERY_H * 3600)]
    checked = manager.check_registers() if due else []
    return {"registers": [{k: v for k, v in c.items() if k != "report"} for c in checked],
            "transitions": manager.advance()}


def _due() -> bool:
    """Alleen als er iets te doen is: zonder register en zonder definitie komt er geen taak bij."""
    try:
        return bool(updater.MANAGER.registers()) or updater.MANAGER.store.count() > 0
    except Exception:
        return False


jobs.every(JOB, 3600, enabled=_due)
