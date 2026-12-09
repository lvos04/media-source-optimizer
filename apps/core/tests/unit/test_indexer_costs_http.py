"""De routes van /api/v1/indexer-costs tegen de echte database (migratie 0770): rollen, opslag en de eis dat een
simulatie de bron en de bij Kosten ingevulde diensten ongemoeid laat."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from mso.domain import outcomes

URL = "/api/v1/indexer-costs"
PAID, FREE, PROVIDER = "direct:betaald", "direct:gratis", "provider:nieuws"


def vul(db: Any) -> None:
    outcomes.upsert_source(PAID, "nzb_indexer", "Betaald", "direct")
    outcomes.upsert_source(FREE, "torrent_indexer", "Gratis", "direct")
    outcomes.upsert_source(PROVIDER, "usenet_provider", "Nieuws", "mso")
    db.execute("INSERT INTO services(source_id, kind, label, billing, amount_cents) VALUES (%s,'usenet_provider',"
               "'Nieuws','monthly',900)", (PROVIDER,))
    now = datetime.now(UTC) - timedelta(minutes=5)
    for i in range(30):
        outcomes.upsert_outcome({"protocol": "usenet", "client": "sabnzbd", "client_ref": f"b{i}",
                                 "title": "Film.2023.1080p", "media_category": "movies", "source_id": PAID,
                                 "status": "success", "size_bytes": 2 * 1024**3, "meta": {"also_from": [FREE]},
                                 "finished_at": now - timedelta(days=i * 19 // 29)})


def test_rollen(client: Any, viewer: Any, operator: Any, db: Any) -> None:
    vul(db)
    for path in ("/overview", "/sources", "/simulations"):
        assert client.get(URL + path).status_code in (401, 403)
        assert viewer.get(URL + path).status_code == 200
    kosten = {"source_id": PAID, "amount_cents": 600, "billing_period": "maand"}
    assert viewer.post(URL + "/subscriptions", json=kosten).status_code == 403
    assert operator.post(URL + "/subscriptions", json=kosten).status_code == 403
    assert viewer.post(URL + "/simulations", json={"source_id": PAID}).status_code == 403
    assert viewer.post(URL + "/simulations/1/stop").status_code == 403
    assert db.scalar("SELECT count(*) FROM indexer_cost_subscriptions") == 0


def test_kosten_simulatie_en_overzicht(admin: Any, operator: Any, db: Any) -> None:
    vul(db)
    voor = db.fetchall("SELECT id, enabled, updated_at FROM sources ORDER BY id"), db.fetchall("SELECT * FROM services")
    kosten = {"source_id": PAID, "amount_cents": 7200, "billing_period": "jaar", "period_start": "2026-11-01"}
    assert admin.post(URL + "/subscriptions", json=kosten).json()["amount_cents"] == 7200
    assert admin.post(URL + "/subscriptions", json={**kosten, "amount_cents": 6000}).json()["amount_cents"] == 6000
    assert admin.post(URL + "/subscriptions", json={**kosten, "source_id": PROVIDER}).status_code == 422
    assert db.scalar("SELECT count(*) FROM indexer_cost_subscriptions") == 1

    bron = {m["source_id"]: m for m in admin.get(URL + "/sources").json()["items"]}
    assert set(bron) == {PAID, FREE}
    assert bron[PAID]["monthly_eur"] == 5.0 and bron[PAID]["verdict"] == "simulatie_nodig"
    assert bron[PAID]["overlap_ratio"] == 1.0 and bron[PAID]["cost_per_gb"] == round(5 / 60, 4)
    assert bron[FREE]["verdict"] == "onvoldoende_meetgegevens"

    assert operator.post(URL + "/simulations", json={"source_id": FREE}).status_code == 422
    sim = operator.post(URL + "/simulations", json={"source_id": PAID, "days": 30}).json()
    assert sim["status"] == "loopt"
    assert operator.post(URL + "/simulations", json={"source_id": PAID}).status_code == 409
    db.execute("UPDATE indexer_cost_simulations SET started_at = now() - interval '25 days' WHERE id=%s", (sim["id"],))
    lopend = operator.post(URL + "/simulations", json={"source_id": PAID, "action": "evalueer"}).json()
    assert lopend["evaluation"]["conclusion"] == "geen_aantoonbaar_verlies" and lopend["status"] == "loopt"
    klaar = operator.post(f"{URL}/simulations/{sim['id']}/stop").json()
    assert klaar["status"] == "gestopt" and klaar["result"]["conclusion"] == "geen_aantoonbaar_verlies"
    assert operator.post(f"{URL}/simulations/{sim['id']}/stop").status_code == 409
    assert admin.get(URL + "/simulations").json()["count"] == 1

    body = admin.get(URL + "/overview").json()
    assert body["indexers"]["monthly_eur"] == 5.0 and body["usenet_providers"]["monthly_eur"] == 9.0
    assert body["savings"]["expected_monthly_eur"] == 5.0 and body["savings"]["expected_yearly_eur"] == 60.0
    assert [r["source_id"] for r in body["recommendations"]["mogelijk_overbodig"]] == [PAID]
    # niets uitgezet, niets opgezegd: bronnen en diensten zijn onveranderd
    assert (db.fetchall("SELECT id, enabled, updated_at FROM sources ORDER BY id"),
            db.fetchall("SELECT * FROM services")) == voor
    acties = {r["action"] for r in db.fetchall("SELECT action FROM audit_log WHERE action LIKE 'indexer_costs.%%'")}
    assert acties == {"indexer_costs.subscription_set", "indexer_costs.simulation_started",
                      "indexer_costs.simulation_stopped"}
