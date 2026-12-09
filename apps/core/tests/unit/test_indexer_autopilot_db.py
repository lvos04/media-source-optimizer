"""Het indexeronderhoud tegen de echte database: migratie 0760, ``DbStore``, de koppeling met registry, metingen,
scores en de inbox van de ontdekking, en de routes met echte rollen. Vereist PostgreSQL (CI-kernproef)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from mso import settings_registry as sr
from mso import state
from mso.features.indexer_autopilot.ports import LivePorts
from mso.features.indexer_autopilot.store import DbStore
from mso.features.indexers import registry

URL = "/api/v1/indexer-autopilot"
AAN = {"indexer_autopilot.auto_manage_indexers": True, "indexer_autopilot.mode": "automatisch_veilig"}


def bron(slug: str) -> None:
    registry.save({"kind": "newznab", "label": slug.capitalize(), "url": f"https://{slug}.example.org",
                   "enabled": True}, slug=slug)


def metingen(db: Any, slug: str, status: str, uren: int) -> None:
    db.execute("INSERT INTO observations(subject,metric,value,labels,ts) SELECT %s::text,'search.ok',%s,"
               "jsonb_build_object('status',%s::text), now() - make_interval(hours => g) "
               "FROM generate_series(1,%s) g", (f"direct:{slug}", 1.0 if status == "ok" else 0.0, status, uren))


def twee_bronnen(db: Any) -> None:
    bron("alfa")
    bron("beta")
    metingen(db, "alfa", "error", 30)   # 30 uur ononderbroken storing
    metingen(db, "beta", "ok", 30)


def test_opslag_bewaart_stand_beslissing_markering_en_cyclus(db: Any) -> None:
    store, nu = DbStore(), datetime.now(UTC)
    assert store.state("nieuw")["manual_override"] is False and store.states() == []
    st = store.state("alfa")
    st.update(manual_override=True, override_reason="zelf", spared_until=nu, changes=[nu.isoformat()], priority=2)
    store.save_state(st)
    store.save_state({**st, "priority": 3})
    terug = store.state("alfa")
    assert terug["priority"] == 3 and terug["changes"] == [nu.isoformat()] and terug["spared_until"] == nu
    assert [s["slug"] for s in store.states()] == ["alfa"]

    actie = store.add_action({"slug": "alfa", "kind": "ontzien", "risk": "automatisch_veilig",
                              "mode": "automatisch_veilig", "status": "advies", "reason": "proef",
                              "evidence": {"n": 1}, "change": {"spared_until": nu.isoformat()}, "actor": "test",
                              "created_at": nu})
    assert actie["id"] and actie["rollback_status"] == "niet_mogelijk" and actie["evidence"] == {"n": 1}
    store.save_action({**actie, "status": "uitgevoerd", "snapshot": {"spared_until": None},
                       "rollback_status": "mogelijk", "evaluate_after": nu + timedelta(hours=1)})
    assert store.action(actie["id"])["snapshot"] == {"spared_until": None}
    assert [a["id"] for a in store.actions(10, ("uitgevoerd",))] == [actie["id"]]
    assert store.actions(10, ("advies",)) == [] and len(store.actions()) == 1 and store.action(999) is None

    store.put_mark("d-1", {"status": "gesluimerd", "snooze_until": nu, "decided_by": "test"})
    store.put_mark("d-1", {"status": "weggezet", "snooze_until": None, "decided_by": "test"})
    assert store.marks()["d-1"]["status"] == "weggezet"
    assert store.last_cycle() is None
    store.add_cycle({"trigger": "test", "actor": "test", "mode": "advies", "started_at": nu, "finished_at": nu,
                     "summary": {"indexers": 0}})
    assert store.last_cycle()["summary"] == {"indexers": 0}


def test_koppeling_leest_echte_metingen(db: Any) -> None:
    twee_bronnen(db)
    db.execute("UPDATE direct_indexers SET daily_quota=100 WHERE slug='beta'")
    registry.count_usage("direct:beta", queries=7)
    rijen = {r["slug"]: r for r in LivePorts().indexers()}
    alfa, beta = rijen["alfa"], rijen["beta"]
    assert alfa["protocol"] == "usenet" and alfa["enabled"] is True and alfa["overlap_key"] == "alfa.example.org"
    assert alfa["health"]["n"] >= 23 and alfa["health"]["failures"] == alfa["health"]["n"]
    assert alfa["health"]["failing_since"] < datetime.now(UTC) - timedelta(hours=29)
    assert beta["health"]["failures"] == 0 and beta["health"]["failing_since"] is None
    assert beta["quota"] == {"used": 7, "limit": 100} and alfa["unsafe"] is None

    metingen(db, "alfa", "ok", 1)       # één goed antwoord van een uur geleden breekt de reeks
    opnieuw = {r["slug"]: r for r in LivePorts().indexers()}["alfa"]["health"]
    assert opnieuw["failing_since"] is None


def test_alleen_lezen_stand_wijzigt_niets(db: Any, admin: Any) -> None:
    twee_bronnen(db)
    sr.put(AAN, "test")
    uit = admin.post(f"{URL}/run-cycle", json={"dry_run": False}).json()
    assert uit["effective_mode"] == "alleen_lezen" and uit["read_only"] is True
    assert registry.get_row("alfa")["enabled"] is True
    assert admin.get(f"{URL}/actions").json()["count"] == 0


def test_volledige_route_uitschakelen_terugdraaien_en_noodstop(db: Any, admin: Any, operator: Any, viewer: Any,
                                                               client: Any, manage_mode: None) -> None:
    assert client.get(f"{URL}/status").status_code == 401
    assert viewer.post(f"{URL}/run-cycle", json={}).status_code == 403
    assert operator.post(f"{URL}/settings", json={"mode": "advies"}).status_code == 403
    assert admin.post(f"{URL}/settings", json={"cooldown_min": 0}).status_code == 422   # onder de ondergrens
    ok = admin.post(f"{URL}/settings", json={"auto_manage_indexers": True, "mode": "automatisch_veilig"})
    assert ok.status_code == 200 and ok.json()["effective_mode"] == "automatisch_veilig"
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='indexer_autopilot.settings'") == 1

    twee_bronnen(db)
    droog = operator.post(f"{URL}/run-cycle").json()
    assert droog["dry_run"] is True and registry.get_row("alfa")["enabled"] is True
    echt = operator.post(f"{URL}/run-cycle", json={"dry_run": False}).json()
    assert ("alfa", "uitschakelen", "uitgevoerd") in [(r["slug"], r["kind"], r["outcome"]) for r in echt["results"]]
    assert registry.get_row("alfa")["enabled"] is False and registry.get_row("beta")["enabled"] is True
    actie = next(a for a in viewer.get(f"{URL}/actions").json()["items"] if a["kind"] == "uitschakelen")
    assert actie["status"] == "uitgevoerd" and actie["rollback_status"] == "mogelijk"
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='indexer_autopilot.applied' AND target='alfa'") == 1
    status = viewer.get(f"{URL}/status").json()
    assert status["last_cycle_at"] and status["cooldown_active"] is True and status["recent_actions_count"] >= 1

    state.set_state("paused", True)
    assert admin.post(f"{URL}/actions/{actie['id']}/rollback", json={"reason": "toch houden"}).status_code == 409
    assert registry.get_row("alfa")["enabled"] is False
    state.set_state("paused", False)
    terug = admin.post(f"{URL}/actions/{actie['id']}/rollback", json={"reason": "toch houden"})
    assert terug.status_code == 200 and registry.get_row("alfa")["enabled"] is True
    assert "alfa" in viewer.get(f"{URL}/status").json()["overrides"]
    opnieuw = operator.post(f"{URL}/run-cycle", json={"dry_run": False}).json()
    assert ("alfa", "uitschakelen", "overgeslagen") in [(r["slug"], r["kind"], r["outcome"])
                                                        for r in opnieuw["results"]]
    assert registry.get_row("alfa")["enabled"] is True
    assert operator.post(f"{URL}/overrides/alfa", json={"locked": False}).json()["manual_override"] is False
    assert "/api/v1/indexer-autopilot" not in admin.get("/api/openapi.json").text


def test_inbox_toont_items_uit_de_ontdekking(db: Any, admin: Any, viewer: Any, manage_mode: None) -> None:
    item = db.scalar("INSERT INTO discovery_inbox(catalog_id,kind,title,ask,why,yields,if_ignored) VALUES "
                     "('bron','betaling_overwegen','Betaalde bron overwegen','vraag','waarom','opbrengst','niets') "
                     "RETURNING id")
    inbox = viewer.get(f"{URL}/inbox").json()
    assert inbox["count"] == 1 and inbox["items"][0]["item_id"] == f"d-{item}"
    assert inbox["items"][0]["requires"] == "betaling"
    assert viewer.get(f"{URL}/status").json()["pending_inbox_count"] == 1
    assert viewer.post(f"{URL}/inbox/d-{item}/decide", json={"decision": "dismiss"}).status_code == 403
    assert admin.post(f"{URL}/inbox/d-{item}/decide", json={"decision": "snooze", "snooze_hours": 4}).status_code == 200
    assert viewer.get(f"{URL}/inbox").json() == {"count": 0, "hidden": 1, "items": []}
    assert db.scalar("SELECT status FROM indexer_autopilot_inbox WHERE item_id=%s", (f"d-{item}",)) == "gesluimerd"
    assert admin.post(f"{URL}/inbox/d-{item}/decide", json={"decision": "dismiss"}).status_code == 200
    assert db.scalar("SELECT status FROM discovery_inbox WHERE id=%s", (item,)) == "open"   # ontdekking ongewijzigd
