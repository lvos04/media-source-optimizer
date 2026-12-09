"""Indexerkosten-API onder ``/api/v1/indexer-costs``: lezen voor een kijker, simulaties voor een operator, bedragen
vastleggen alleen voor een beheerder. Geen enkele route zet een bron uit of zegt iets op; er is geen koppeling met een
betaal- of opzegdienst. Machine-sleutels komen hier niet binnen (niet in de vaste leeslijst van ``machine_keys``)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from mso import settings_registry as sr
from mso.audit import audit
from mso.auth import Principal, require
from mso.db import Database, get_db, jsonb
from mso.domain.outcomes import outcome_at
from mso.features.costs.analysis import monthly_cost
from mso.features.indexer_costs import engine
from mso.security import limiter

# shortcut: buiten de OpenAPI-export gehouden, want dat ene gedeelde bestand is niet van dit spoor; zet dit aan en
# genereer de export opnieuw zodra de sporen na elkaar gemerged worden.
router = APIRouter(prefix="/api/v1/indexer-costs", tags=["indexer-costs"], include_in_schema=False)
INDEXER_KINDS = ("nzb_indexer", "torrent_indexer", "tracker", "spotweb", "header_index")
PROVIDER_KINDS = ("usenet_provider", "block_account")
MAX_ROWS = 50_000


class SimulationBody(BaseModel):
    source_id: str = Field(min_length=1, max_length=200)
    action: Literal["start", "evalueer"] = "start"
    days: int = Field(30, ge=engine.MIN_SAMPLE_DAYS, le=90)
    note: str = Field("", max_length=300)


class SubscriptionBody(BaseModel):
    source_id: str = Field(min_length=1, max_length=200)
    amount_cents: int = Field(ge=0, le=1_000_000)
    billing_period: Literal["maand", "jaar"]
    period_start: date | None = None
    note: str = Field("", max_length=300)


# ------------------------------------------------------------------ lezen uit de database
def _sources(db: Database) -> list[dict[str, Any]]:
    return db.fetchall(
        "SELECT s.id, s.kind, s.label, s.private, s.enabled, c.amount_cents, c.billing_period, c.period_start, "
        "v.billing AS svc_billing, v.amount_cents AS svc_cents, v.currency AS svc_currency, "
        "v.price_missing AS svc_missing FROM sources s "
        "LEFT JOIN indexer_cost_subscriptions c ON c.source_id = s.id "
        "LEFT JOIN LATERAL (SELECT * FROM services x WHERE x.source_id = s.id AND x.active ORDER BY x.id DESC "
        "LIMIT 1) v ON true WHERE s.kind = ANY(%s::text[]) ORDER BY s.label", (list(INDEXER_KINDS),))


def _rows(db: Database, since: datetime, until: datetime) -> list[dict[str, Any]]:
    at = outcome_at()
    return db.fetchall(
        "SELECT source_id, status, release_key, title, media_category, size_bytes, downloaded_bytes, meta, "
        f"{at} AS ts FROM download_outcomes WHERE status IN ('success', 'failed') AND source_id IS NOT NULL "
        f"AND {at} >= %s AND {at} <= %s ORDER BY id DESC LIMIT %s", (since, until, MAX_ROWS))


def _analyse(db: Database, period_days: int) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    sims = {r["source_id"]: r for r in db.fetchall(
        "SELECT DISTINCT ON (source_id) * FROM indexer_cost_simulations ORDER BY source_id, id DESC")}
    return engine.analyse(_sources(db), _rows(db, now - timedelta(days=period_days), now), sims,
                          period_days=period_days, min_sample=int(sr.get("costs.min_sample")))


def _period(period_days: int | None) -> int:
    return period_days or int(sr.get("costs.default_period_days"))


def _evaluate(db: Database, sim: dict[str, Any]) -> dict[str, Any]:
    """Meet alleen het venster van de simulatie; schrijft niets en zet niets uit."""
    until = sim.get("stopped_at") or datetime.now(UTC)
    days_run = max((until - sim["started_at"]).days, 0)
    items = engine.analyse(_sources(db), _rows(db, sim["started_at"], until), period_days=max(days_run, 1),
                           min_sample=int(sr.get("costs.min_sample")))
    m = next((i for i in items if i["source_id"] == sim["source_id"]), None)
    if m is None:
        raise HTTPException(404, detail="De bron van deze simulatie bestaat niet meer")
    return engine.evaluate_simulation(m, days_run)


def _providers(db: Database) -> dict[str, Any]:
    total, unknown = 0, []
    for s in db.fetchall("SELECT * FROM services WHERE active AND kind = ANY(%s::text[]) ORDER BY id",
                         (list(PROVIDER_KINDS),)):
        cents = monthly_cost(s)["monthly_cents"] if s["currency"] == "EUR" else None
        if cents is None:
            unknown.append(s["label"])
        else:
            total += cents
    return {"what": "het downloaden van artikelen (verbindingen, retentie, blokken)",
            "monthly_eur": engine.eur(total), "yearly_eur": engine.eur(total * 12), "price_unknown": unknown,
            "note": "Alleen ter vergelijking getoond: de optimizer beoordeelt geen Usenet-providers en telt hun "
                    "kosten nooit mee in de mogelijke besparing."}


# ------------------------------------------------------------------ lezen (kijker)
@router.get("/overview")
def overview(period_days: int | None = Query(None, ge=7, le=365),
             _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    db, days = get_db(), _period(period_days)
    items = _analyse(db, days)
    saving = engine.savings(items)
    priced = [m for m in items if m["monthly_cents"] is not None]
    total = sum(m["monthly_cents"] for m in priced)
    succ = sum(m["successful_downloads"] for m in items)

    def side(paid: bool) -> dict[str, Any]:
        group = [m for m in items if (m["paid"] != "gratis") == paid]
        n = sum(m["successful_downloads"] for m in group)
        return {"sources": len(group), "successful_downloads": n, "share": engine.ratio(n, succ),
                "unique_downloads": sum(m["unique_downloads"] for m in group),
                "unique_downloads_max": sum(m["unique_downloads_max"] for m in group)}

    short = [m["label"] for m in items if not m["sufficient"]]
    notices = [engine.NOOIT_OPZEGGEN, engine.PROVIDER_NOTE, *saving["notices"]]
    if short:
        notices.append(f"Onvoldoende meetgegevens voor {len(short)} bron(nen): {', '.join(short[:10])}. "
                       "Daarover doet MSO geen uitspraak.")
    return {
        "period_days": days,
        "indexers": {"what": "het vinden van releases (NZB- of torrentbestanden, API-quotum)",
                     "monthly_eur": engine.eur(total), "yearly_eur": engine.eur(total * 12),
                     "paid": sum(1 for m in items if m["paid"] == "betaald"),
                     "free": sum(1 for m in items if m["paid"] == "gratis"),
                     "price_unknown": [m["label"] for m in items if m["monthly_cents"] is None]},
        "usenet_providers": _providers(db),
        "savings": saving,
        "coverage": {"free": side(False), "paid": side(True)},
        "recommendations": {v: [{"source_id": m["source_id"], "label": m["label"], "monthly_eur": m["monthly_eur"],
                                 "explanation": m["explanation"]} for m in items if m["verdict"] == v]
                            for v in ("mogelijk_overbodig", "simulatie_nodig", "simulatie_loopt",
                                      "aantoonbare_unieke_waarde", "gratis_aanvullende_dekking",
                                      "onvoldoende_meetgegevens")},
        "notices": notices,
    }


@router.get("/sources")
def sources(period_days: int | None = Query(None, ge=7, le=365),
            _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    days = _period(period_days)
    items = [engine.public(m) for m in _analyse(get_db(), days)]
    return {"items": items, "count": len(items), "period_days": days,
            "min_sample": int(sr.get("costs.min_sample")), "min_sample_days": engine.MIN_SAMPLE_DAYS,
            "notices": [engine.NOOIT_OPZEGGEN, engine.PROVIDER_NOTE]}


@router.get("/simulations")
def list_simulations(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    items = get_db().fetchall(
        "SELECT m.*, s.label FROM indexer_cost_simulations m LEFT JOIN sources s ON s.id = m.source_id "
        "ORDER BY m.id DESC LIMIT 200")
    return {"items": items, "count": len(items), "notices": [engine.NOOIT_OPZEGGEN]}


# ------------------------------------------------------------------ simulaties (operator)
def _indexer(db: Database, source_id: str) -> dict[str, Any]:
    src = db.fetchone("SELECT id, kind, label FROM sources WHERE id=%s", (source_id,))
    if src is None:
        raise HTTPException(404, detail="Onbekende bron")
    if src["kind"] in PROVIDER_KINDS:
        raise HTTPException(422, detail="Dit is een Usenet-provider; die hoort bij Kosten, niet bij indexerkosten")
    if src["kind"] not in INDEXER_KINDS:
        raise HTTPException(422, detail="Deze bron is geen indexer")
    return src


@router.post("/simulations")
def simulate(body: SimulationBody, p: Principal = Depends(require("operator"))) -> dict[str, Any]:
    """Start een schaduwsimulatie voor één betaalde indexer, of evalueer de lopende. De bron blijft gewoon werken."""
    db = get_db()
    src = _indexer(db, body.source_id)
    running = db.fetchone("SELECT * FROM indexer_cost_simulations WHERE source_id=%s AND status='loopt'", (src["id"],))
    if body.action == "evalueer":
        if running is None:
            raise HTTPException(404, detail="Voor deze bron loopt geen simulatie")
        return {**running, "evaluation": _evaluate(db, running), "notice": engine.NOOIT_OPZEGGEN}
    if engine.price(next(s for s in _sources(db) if s["id"] == src["id"]))[0] == "gratis":
        raise HTTPException(422, detail="Een simulatie is alleen bedoeld voor een betaalde indexer")
    ok, wait = limiter.hit("indexer_costs.simulation", p.actor, 10, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel simulaties gestart; wacht {int(wait) + 1} s")
    try:
        sim = None if running else db.fetchone(
            "INSERT INTO indexer_cost_simulations(source_id, planned_days, note, started_by) VALUES (%s,%s,%s,%s) "
            "RETURNING *", (src["id"], body.days, body.note, p.actor))
    except psycopg.errors.UniqueViolation:
        sim = None
    if sim is None:
        raise HTTPException(409, detail="Voor deze bron loopt al een simulatie")
    audit(p.actor, "indexer_costs.simulation_started", f"Schaduwsimulatie gestart voor {src['label']}",
          target=src["id"], detail={"simulation": sim["id"], "days": body.days})
    return {**sim, "notice": engine.NOOIT_OPZEGGEN}


@router.post("/simulations/{sim_id}/stop")
def stop_simulation(sim_id: int, p: Principal = Depends(require("operator"))) -> dict[str, Any]:
    """Stop de simulatie en leg de uitkomst vast. Er wordt niets uitgezet, verwijderd of opgezegd."""
    db = get_db()
    sim = db.fetchone("SELECT * FROM indexer_cost_simulations WHERE id=%s", (sim_id,))
    if sim is None:
        raise HTTPException(404, detail="Onbekende simulatie")
    if sim["status"] != "loopt":
        raise HTTPException(409, detail="Deze simulatie is al gestopt")
    now = datetime.now(UTC)
    result = _evaluate(db, {**sim, "stopped_at": now})
    done = db.fetchone(
        "UPDATE indexer_cost_simulations SET status='gestopt', stopped_by=%s, stopped_at=%s, result=%s "
        "WHERE id=%s AND status='loopt' RETURNING *", (p.actor, now, jsonb(result), sim_id))
    if done is None:
        raise HTTPException(409, detail="Deze simulatie is al gestopt")
    audit(p.actor, "indexer_costs.simulation_stopped", f"Schaduwsimulatie gestopt: {result['conclusion']}",
          target=sim["source_id"], detail={"simulation": sim_id, "conclusion": result["conclusion"]})
    return {**done, "notice": engine.NOOIT_OPZEGGEN}


# ------------------------------------------------------------------ bedragen (beheerder)
@router.post("/subscriptions")
def set_subscription(body: SubscriptionBody, p: Principal = Depends(require("admin"))) -> dict[str, Any]:
    """Leg het zelf betaalde bedrag van één indexer vast. Dit is boekhouding: MSO sluit of beëindigt niets."""
    db = get_db()
    src = _indexer(db, body.source_id)
    row = db.fetchone(
        "INSERT INTO indexer_cost_subscriptions(source_id, amount_cents, billing_period, period_start, note, "
        "updated_by) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (source_id) DO UPDATE SET "
        "amount_cents=EXCLUDED.amount_cents, billing_period=EXCLUDED.billing_period, "
        "period_start=EXCLUDED.period_start, note=EXCLUDED.note, updated_by=EXCLUDED.updated_by, updated_at=now() "
        "RETURNING *", (src["id"], body.amount_cents, body.billing_period, body.period_start, body.note, p.actor))
    audit(p.actor, "indexer_costs.subscription_set", f"Indexerkosten vastgelegd voor {src['label']}",
          target=src["id"], detail={"amount_cents": body.amount_cents, "billing_period": body.billing_period})
    return {**(row or {}), "label": src["label"], "cost_kind": "indexer"}
