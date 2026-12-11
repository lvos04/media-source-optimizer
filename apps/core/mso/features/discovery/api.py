"""Ontdekking-API onder ``/api/v1/discovery``: lezen voor een kijker, een ronde starten voor een operator, al het
overige (catalogus toevoegen, kiezen, sleutel, activeren, uitzetten, terugzetten) alleen voor een beheerder.
Machine-sleutels komen hier niet binnen: de routes staan niet in de vaste leeslijst van ``machine_keys``."""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from mso import jobs, state
from mso import settings_registry as sr
from mso.audit import audit
from mso.auth import Principal, require
from mso.db import get_db
from mso.features.discovery import catalog, inbox, workflow
from mso.features.discovery.classify import CLASSES, COST_KIND
from mso.security import limiter

# shortcut: buiten de OpenAPI-export gehouden, want dat ene gedeelde bestand is niet van dit spoor; zet dit aan en
# genereer de export opnieuw zodra de sporen na elkaar gemerged worden (checklist §4.3).
router = APIRouter(prefix="/api/v1/discovery", tags=["ontdekken"], include_in_schema=False)
JOB = "discovery.run"
INDEXER_KINDS = ("nzb_indexer", "torrent_indexer", "spotweb")
PROVIDER_KINDS = ("usenet_provider", "block_account")
Klasse = Literal["K1", "K2", "K3", "K4", "K5", "K6", "K7", "K8"]
Stand = Literal["ontdekt", "wacht_op_jou", "proef", "actief", "quarantaine", "uit"]


class ImportBody(BaseModel):
    content: str = Field(min_length=2, max_length=catalog.MAX_BYTES)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class SecretBody(BaseModel):
    value: str = Field(min_length=1, max_length=4000)


class ReasonBody(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


def _view(e: dict[str, Any]) -> dict[str, Any]:
    name, meaning, allowed = CLASSES[e["access_class"]]
    keys = ("id", "catalog", "trust", "catalog_version", "label", "adapter", "protocol", "url", "languages",
            "categories", "scopes", "access", "provenance", "access_class", "class_reason", "present", "lifecycle",
            "reason", "approved", "owner_disabled", "duplicate_of", "trial_until", "ok_probes",
            "consecutive_failures", "last_probe_at", "last_error")
    return {**{k: e[k] for k in keys}, "class_name": name, "class_meaning": meaning, "mso_may": allowed,
            "indexer_cost": COST_KIND[e["access_class"]], "license": e["provenance"].get("license"),
            "definition_id": (e["access"] or {}).get("definition_id")}


# ------------------------------------------------------------------ lezen (kijker)
@router.get("/classes")
def classes(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return {"items": [{"class": k, "name": n, "meaning": m, "mso_may": a, "indexer_cost": COST_KIND[k]}
                      for k, (n, m, a) in CLASSES.items()]}


LIVE = "access->>'example' IS DISTINCT FROM 'true'"  # vaste tekst: een echte regel, geen meegeleverd voorbeeld


@router.get("/catalog")
def list_catalog(access_class: Klasse | None = None, protocol: Literal["usenet", "torrent"] | None = None,
                 lifecycle: Stand | None = None, _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    items = [_view(e) for e in catalog.entries(access_class=access_class, protocol=protocol, lifecycle=lifecycle)]
    return {"items": items, "count": len(items)}


@router.get("/status")
def status(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    db = get_db()
    return {
        "preference": sr.get("indexers.onboarding_preference"),
        "enabled": bool(sr.get("discovery.enabled")),
        "interval_h": int(sr.get("discovery.interval_h")),
        "automation": state.automation_allowed(),
        "by_lifecycle": {r["lifecycle"]: r["n"] for r in db.fetchall(
            "SELECT s.lifecycle, count(*) AS n FROM discovery_state s LEFT JOIN indexer_catalog c "
            f"ON c.id = s.catalog_id WHERE c.id IS NULL OR c.{LIVE} GROUP BY s.lifecycle")},
        "by_class": {r["access_class"]: r["n"] for r in db.fetchall(
            f"SELECT access_class, count(*) AS n FROM indexer_catalog WHERE present AND {LIVE} "
            "GROUP BY access_class")},
        # meegeleverde voorbeeldregels (``access.example``) staan apart en tellen niet mee in de totalen hierboven
        "examples": int(db.scalar(f"SELECT count(*) FROM indexer_catalog WHERE present AND NOT {LIVE}") or 0),
        "waiting": inbox.waiting(db)["count"],
        "last_run": db.fetchone("SELECT * FROM discovery_runs ORDER BY id DESC LIMIT 1"),
    }


@router.get("/runs")
def runs(limit: int = Query(20, ge=1, le=200), _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return {"items": get_db().fetchall("SELECT * FROM discovery_runs ORDER BY id DESC LIMIT %s", (limit,))}


@router.get("/inbox")
def waiting(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return inbox.waiting()


@router.get("/costs")
def costs(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    """Indexerkosten en Usenet-providerkosten in twee aparte blokken; er is bewust geen gezamenlijk totaal (§5.6)."""
    rows = get_db().fetchall(
        "SELECT s.id, s.kind, s.label, s.enabled, v.billing, v.amount_cents, v.currency FROM sources s "
        "LEFT JOIN services v ON v.source_id = s.id AND v.active "
        "WHERE s.kind = ANY(%s::text[]) ORDER BY s.label", ([*INDEXER_KINDS, *PROVIDER_KINDS],))
    return {
        "indexers": {
            "what": "het vinden van releases (NZB- of torrentbestanden, API-quotum)",
            "items": [r for r in rows if r["kind"] in INDEXER_KINDS],
            "catalog_by_cost": {r["cost"]: r["n"] for r in get_db().fetchall(
                "SELECT CASE WHEN access_class IN ('K1','K2','K3','K7') THEN 'gratis' WHEN access_class='K4' "
                "THEN 'betaald' WHEN access_class='K8' THEN 'geblokkeerd' ELSE 'verplichting' END AS cost, "
                f"count(*) AS n FROM indexer_catalog WHERE present AND {LIVE} GROUP BY 1")},
        },
        "usenet_providers": {
            "what": "het downloaden van artikelen (verbindingen, retentie, blokken)",
            "items": [r for r in rows if r["kind"] in PROVIDER_KINDS],
            "note": "De ontdekking beoordeelt en wijzigt geen Usenet-providers.",
        },
    }


# ------------------------------------------------------------------ ronde (operator) en periodieke taak
@router.post("/run")
def start_run(p: Principal = Depends(require("operator"))) -> dict[str, Any]:
    ok, wait = limiter.hit("discovery.run", p.actor, 3, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel ontdekkingsrondes; wacht {int(wait) + 1} s")
    job = jobs.enqueue(JOB, {"trigger": "handmatig"}, idempotency_key=f"{JOB}:handmatig:{int(time.time()) // 60}",
                       max_attempts=1, created_by=p.actor)
    audit(p.actor, "discovery.run_requested", "Ontdekkingsronde gestart")
    return {"job_id": job["id"], "status": job["status"]}


@jobs.handler(JOB)
def run_job(ctx: jobs.JobContext) -> dict[str, Any]:
    return workflow.run(str(ctx.payload.get("trigger") or "periodiek"))


def _due() -> bool:
    """Dagelijks (instelbaar): de planner kijkt elk uur of de vorige ronde lang genoeg geleden is."""
    try:
        if not sr.get("discovery.enabled"):
            return False
        return not get_db().scalar(
            "SELECT count(*) FROM discovery_runs WHERE started_at > now() - make_interval(hours => %s)",
            (int(sr.get("discovery.interval_h")),))
    except Exception:
        return False


jobs.every(JOB, 3600, {"trigger": "periodiek"}, enabled=_due)


# ------------------------------------------------------------------ handelingen (beheerder)
@router.post("/catalog/import")
def import_catalog(body: ImportBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    """Een beheerder levert de inhoud van een catalogus zelf aan; MSO haalt hiervoor niets van internet."""
    try:
        doc = catalog.parse(body.content, sha256=body.sha256)
    except catalog.CatalogRejected as exc:
        audit(p.actor, "discovery.catalog_rejected", str(exc))
        raise HTTPException(422, detail=str(exc)) from exc
    if doc.catalog == catalog.BUNDLED["catalog"]:
        raise HTTPException(422, detail="Deze catalogusnaam is voorbehouden aan de meegeleverde catalogus")
    result = catalog.store(doc, trust="beheerder", actor=p.actor)
    # meteen opnieuw beoordelen: een regel die nu K8 is moet niet tot de volgende dag actief blijven
    jobs.enqueue(JOB, {"trigger": "catalogus"}, idempotency_key=f"{JOB}:catalogus:{int(time.time()) // 60}",
                 max_attempts=1, created_by=p.actor)
    return result


@router.post("/entries/{catalog_id}/choose")
def choose(catalog_id: str, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return _view(workflow.choose(catalog_id, p.actor))


@router.post("/entries/{catalog_id}/secret")
def set_secret(catalog_id: str, body: SecretBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    workflow.set_secret(catalog_id, body.value, p.actor)
    return {"id": catalog_id, "secret": "ingesteld"}


@router.post("/entries/{catalog_id}/activate")
def activate(catalog_id: str, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return _view(workflow.activate(catalog_id, p.actor))


@router.post("/entries/{catalog_id}/disable")
def disable(catalog_id: str, body: ReasonBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return _view(workflow.disable(catalog_id, p.actor, body.reason))


@router.post("/entries/{catalog_id}/reactivate")
def reactivate(catalog_id: str, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    return _view(workflow.reactivate(catalog_id, p.actor))
