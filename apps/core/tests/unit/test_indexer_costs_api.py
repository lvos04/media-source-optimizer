"""Routes onder /api/v1/indexer-costs met een nagebootste database: vaste paden en rollen, het onderscheid tussen
indexer- en Usenet-providerkosten, de schaduwsimulatie en de harde eis dat er nooit iets wordt opgezegd of uitgezet."""

from __future__ import annotations

import inspect
import pathlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from mso.auth import Principal
from mso.features.indexer_costs import api, engine

PAID, FREE, PROVIDER = "direct:betaald", "direct:gratis", "provider:nieuws"
P = Principal(username="tester", role="admin")


class FakeDb:
    def __init__(self) -> None:
        self.sources = [{"id": PAID, "kind": "nzb_indexer", "label": "Betaald", "private": False, "enabled": True},
                        {"id": FREE, "kind": "torrent_indexer", "label": "Gratis", "private": False, "enabled": True},
                        {"id": PROVIDER, "kind": "usenet_provider", "label": "Nieuws", "private": False,
                         "enabled": True}]
        self.rows: list[dict[str, Any]] = []
        self.sims: list[dict[str, Any]] = []
        self.subs: dict[str, dict[str, Any]] = {}
        self.services = [{"id": 1, "kind": "usenet_provider", "label": "Nieuws", "billing": "monthly",
                          "amount_cents": 900, "currency": "EUR", "price_missing": False, "active": True}]
        self.writes: list[str] = []

    def fetchall(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        if "FROM sources s" in sql:
            empty = {"amount_cents": None, "billing_period": None, "period_start": None}
            return [{**s, "svc_billing": None, "svc_cents": None, "svc_currency": None, "svc_missing": None,
                     **self.subs.get(s["id"], empty)} for s in self.sources if s["kind"] in params[0]]
        if "FROM download_outcomes" in sql:
            return [r for r in self.rows if params[0] <= r["ts"] <= params[1]]
        if "DISTINCT ON (source_id)" in sql:
            return list({s["source_id"]: s for s in self.sims}.values())
        if "FROM services" in sql:
            return self.services
        if "FROM indexer_cost_simulations m" in sql:
            return self.sims[::-1]
        raise AssertionError(sql)

    def fetchone(self, sql: str, params: Any = None) -> dict[str, Any] | None:
        if not sql.startswith("SELECT"):
            self.writes.append(sql)
        if sql.startswith("SELECT id, kind, label FROM sources"):
            return next((s for s in self.sources if s["id"] == params[0]), None)
        if "WHERE source_id=%s AND status='loopt'" in sql:
            return next((s for s in self.sims if s["source_id"] == params[0] and s["status"] == "loopt"), None)
        if sql.startswith("SELECT * FROM indexer_cost_simulations WHERE id"):
            return next((s for s in self.sims if s["id"] == params[0]), None)
        if sql.startswith("INSERT INTO indexer_cost_simulations"):
            sim = {"id": len(self.sims) + 1, "source_id": params[0], "status": "loopt", "planned_days": params[1],
                   "note": params[2], "started_by": params[3], "started_at": datetime.now(UTC), "stopped_at": None,
                   "result": None}
            self.sims.append(sim)
            return sim
        if sql.startswith("UPDATE indexer_cost_simulations"):
            sim = next(s for s in self.sims if s["id"] == params[3])
            sim.update(status="gestopt", stopped_by=params[0], stopped_at=params[1], result=params[2].obj)
            return sim
        if sql.startswith("INSERT INTO indexer_cost_subscriptions"):
            self.subs[params[0]] = {"amount_cents": params[1], "billing_period": params[2], "period_start": params[3]}
            return {"source_id": params[0], **self.subs[params[0]]}
        raise AssertionError(sql)


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> FakeDb:
    fake = FakeDb()
    monkeypatch.setattr(api, "get_db", lambda: fake)
    monkeypatch.setattr(api, "audit", lambda *a, **kw: 1)
    monkeypatch.setattr(api.sr, "get", lambda key, db=None: {"costs.min_sample": 10,
                                                             "costs.default_period_days": 30}[key])
    return fake


def dl(sid: str, n: int, also: list[str] | None, days: int = 20, title: str = "Film.2023.1080p") -> list[dict]:
    now = datetime.now(UTC) - timedelta(minutes=1)
    return [{"source_id": sid, "status": "success", "release_key": None, "title": title, "media_category": "movies",
             "size_bytes": engine.GB, "downloaded_bytes": None, "meta": {} if also is None else {"also_from": also},
             "ts": now - timedelta(days=i * (days - 1) // max(n - 1, 1))} for i in range(n)]


def test_vaste_paden_en_rollen() -> None:
    def rol(route: Any) -> str:
        dep = next(p.default.dependency for p in inspect.signature(route.endpoint).parameters.values()
                   if hasattr(p.default, "dependency"))
        return inspect.getclosurevars(dep).nonlocals["role"]

    routes = {(sorted(r.methods)[0], r.path): rol(r) for r in api.router.routes}
    base = "/api/v1/indexer-costs"
    assert routes == {
        ("GET", f"{base}/overview"): "viewer", ("GET", f"{base}/sources"): "viewer",
        ("GET", f"{base}/simulations"): "viewer", ("POST", f"{base}/simulations"): "operator",
        ("POST", f"{base}/simulations/{{sim_id}}/stop"): "operator", ("POST", f"{base}/subscriptions"): "admin"}
    assert api.router.tags == ["indexer-costs"] and api.router.include_in_schema is False


def test_overzicht_scheidt_indexer_en_providerkosten(db: FakeDb) -> None:
    api.set_subscription(api.SubscriptionBody(source_id=PAID, amount_cents=6000, billing_period="jaar"), P)
    db.rows = dl(PAID, 20, [FREE]) + dl(PAID, 5, []) + dl(FREE, 20, [])
    body = api.overview(None, P)
    assert body["indexers"]["monthly_eur"] == 5.0 and body["indexers"]["yearly_eur"] == 60.0
    assert (body["indexers"]["paid"], body["indexers"]["free"]) == (1, 1)
    assert body["usenet_providers"]["monthly_eur"] == 9.0          # apart blok, nooit opgeteld of als besparing
    assert "total" not in body and "monthly_eur" not in body
    assert body["savings"]["max_monthly_eur"] == 0.0               # 20% uniek: aantoonbare waarde, geen besparing
    assert [r["source_id"] for r in body["recommendations"]["aantoonbare_unieke_waarde"]] == [PAID]
    assert [r["source_id"] for r in body["recommendations"]["gratis_aanvullende_dekking"]] == [FREE]
    assert body["coverage"]["paid"]["successful_downloads"] == 25 and body["coverage"]["free"]["share"] == 0.4444
    assert any("nooit een abonnement op" in n for n in body["notices"])
    assert any("geen gratis toegang tot een betaalde Usenet-provider" in n for n in body["notices"])
    # de provider is geen indexerbron
    assert {m["source_id"] for m in api.sources(None, P)["items"]} == {PAID, FREE}


def test_zonder_meetgegevens_meldt_het_overzicht_dat_eerlijk(db: FakeDb) -> None:
    body = api.overview(None, P)
    assert body["savings"]["confidence_level"] == "onbekend" and body["savings"]["expected_monthly_eur"] == 0.0
    assert body["indexers"]["price_unknown"] == ["Betaald"]
    assert len(body["recommendations"]["onvoldoende_meetgegevens"]) == 2
    assert any("Onvoldoende meetgegevens voor 2 bron" in n for n in body["notices"])
    item = api.sources(None, P)["items"][0]
    assert item["data_status"] == "onvoldoende_meetgegevens" and item["uncertainty"]["level"] == "hoog"
    for key in ("unique_downloads", "unique_share", "overlap_ratio", "success_rate", "cost_per_download",
                "cost_per_unique_download", "cost_per_gb", "contribution_4k", "contribution_anime",
                "contribution_rare", "hypothetical_disable_impact", "explanation"):
        assert key in item


def test_kosten_vastleggen_alleen_voor_indexers(db: FakeDb) -> None:
    out = api.set_subscription(api.SubscriptionBody(source_id=PAID, amount_cents=500, billing_period="maand"), P)
    assert out["cost_kind"] == "indexer" and out["amount_cents"] == 500
    with pytest.raises(HTTPException) as provider:
        api.set_subscription(api.SubscriptionBody(source_id=PROVIDER, amount_cents=900, billing_period="maand"), P)
    assert provider.value.status_code == 422 and "Usenet-provider" in provider.value.detail
    with pytest.raises(HTTPException) as onbekend:
        api.set_subscription(api.SubscriptionBody(source_id="direct:weg", amount_cents=1, billing_period="jaar"), P)
    assert onbekend.value.status_code == 404
    with pytest.raises(ValueError):
        api.SubscriptionBody(source_id=PAID, amount_cents=-1, billing_period="maand")
    with pytest.raises(ValueError):
        api.SubscriptionBody(source_id=PAID, amount_cents=1, billing_period="kwartaal")


def test_simulatie_starten_evalueren_en_stoppen(db: FakeDb) -> None:
    api.set_subscription(api.SubscriptionBody(source_id=PAID, amount_cents=600, billing_period="maand"), P)
    db.rows = dl(PAID, 30, [FREE]) + dl(FREE, 30, [])
    assert api.sources(None, P)["items"][0]["verdict"] == "simulatie_nodig"
    for sid, code in ((FREE, 422), (PROVIDER, 422), ("direct:weg", 404)):
        with pytest.raises(HTTPException) as fout:
            api.simulate(api.SimulationBody(source_id=sid), P)
        assert fout.value.status_code == code
    with pytest.raises(ValueError):
        api.SimulationBody(source_id=PAID, days=3)                 # korter dan het minimale meetvenster
    with pytest.raises(HTTPException) as geen:
        api.simulate(api.SimulationBody(source_id=PAID, action="evalueer"), P)
    assert geen.value.status_code == 404

    sim = api.simulate(api.SimulationBody(source_id=PAID, days=30), P)
    assert sim["status"] == "loopt" and "nooit een abonnement op" in sim["notice"]
    with pytest.raises(HTTPException) as dubbel:
        api.simulate(api.SimulationBody(source_id=PAID), P)
    assert dubbel.value.status_code == 409
    # net gestart: nog geen meetgegevens in het venster, dus geen oordeel
    assert api.simulate(api.SimulationBody(source_id=PAID, action="evalueer"), P)["evaluation"]["conclusion"] == (
        "onvoldoende_meetgegevens")
    assert api.sources(None, P)["items"][0]["verdict"] == "simulatie_loopt"
    vroeg = api.stop_simulation(sim["id"], P)
    assert vroeg["result"]["conclusion"] == "onvoldoende_meetgegevens"
    assert api.sources(None, P)["items"][0]["verdict"] == "simulatie_nodig"      # te vroeg gestopt telt niet
    with pytest.raises(HTTPException) as al:
        api.stop_simulation(sim["id"], P)
    assert al.value.status_code == 409
    with pytest.raises(HTTPException) as weg:
        api.stop_simulation(99, P)
    assert weg.value.status_code == 404

    # een simulatie die lang genoeg liep zonder verlies: pas dan "mogelijk overbodig" en een besparing met marge
    lang = api.simulate(api.SimulationBody(source_id=PAID, days=30), P)
    db.sims[-1]["started_at"] = datetime.now(UTC) - timedelta(days=25)
    klaar = api.stop_simulation(lang["id"], P)
    assert klaar["result"]["conclusion"] == "geen_aantoonbaar_verlies" and klaar["result"]["days_run"] == 25
    assert klaar["result"]["cancelled_anything"] is False
    body = api.overview(None, P)
    assert [r["source_id"] for r in body["recommendations"]["mogelijk_overbodig"]] == [PAID]
    assert body["savings"]["expected_monthly_eur"] == 6.0 and body["savings"]["expected_yearly_eur"] == 72.0
    assert body["savings"]["confidence_level"] == "hoog" and body["savings"]["sample_days"] == 20
    assert len(api.list_simulations(P)["items"]) == 2


def test_nooit_opzeggen_of_uitzetten(db: FakeDb) -> None:
    api.set_subscription(api.SubscriptionBody(source_id=PAID, amount_cents=600, billing_period="maand"), P)
    db.rows = dl(PAID, 30, [FREE])
    sim = api.simulate(api.SimulationBody(source_id=PAID), P)
    db.sims[-1]["started_at"] = datetime.now(UTC) - timedelta(days=25)
    api.stop_simulation(sim["id"], P)
    api.overview(None, P)
    # elke schrijfactie raakt alleen de eigen tabellen; de bron en zijn prijs bij Kosten blijven onaangeroerd
    assert db.writes and all(re.match(r"(INSERT INTO|UPDATE) indexer_cost_(simulations|subscriptions)\b", w)
                             for w in db.writes)
    assert all(s["enabled"] for s in db.sources) and db.subs[PAID]["amount_cents"] == 600

    code = "\n".join(p.read_text() for p in pathlib.Path(engine.__file__).parent.glob("*.py"))
    for verboden in ("httpx", "requests", "urllib", "aiohttp", "socket", "subprocess", "DELETE", "UPDATE sources",
                     "UPDATE services", "INSERT INTO services", "enabled=false", "enabled = false", "jobs."):
        assert verboden not in code, verboden
    paths = " ".join(r.path for r in api.router.routes)
    assert not re.search(r"cancel|opzeg|unsubscribe|disable", paths)
    assert not any("DELETE" in r.methods for r in api.router.routes)
