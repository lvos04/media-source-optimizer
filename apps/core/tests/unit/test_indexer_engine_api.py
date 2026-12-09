"""Routes onder ``/api/v1/indexer-engine``: aanmelding, rollen, CSRF, audit en geen wijziging via GET
(dreigingsmodel 4.14 en 4.15). Draait met de gewone testdatabase."""

from __future__ import annotations

from typing import Any

import pytest

from mso.features.indexer_engine import health
from mso.features.indexer_engine.breaker import BREAKERS
from mso.features.indexer_engine.contract import HealthResult

BASE = "/api/v1/indexer-engine"
MUTATING = [f"{BASE}/health/demo", f"{BASE}/breakers/direct:demo/reset"]


@pytest.fixture(autouse=True)
def clean_breakers() -> Any:
    BREAKERS.clear()
    yield
    BREAKERS.clear()


def add_indexer(db: Any, slug: str = "demo") -> None:
    db.execute("INSERT INTO direct_indexers(slug, kind, label, url) VALUES (%s, 'newznab', 'Demo', %s)",
               (slug, "https://indexer.example"))


def test_zonder_aanmelding_401(client: Any) -> None:
    assert client.get(BASE).status_code == 401
    for path in MUTATING:
        assert client.post(path).status_code == 401, path


def test_rollen_viewer_leest_operator_test_beheerder_wijzigt(viewer: Any, operator: Any, admin: Any) -> None:
    body = viewer.get(BASE)
    assert body.status_code == 200
    assert "breaker_open" in body.json()["statuses"] and body.json()["limits"]["max_redirects"] == 3
    for path in MUTATING:
        assert viewer.post(path).status_code == 403, path
    assert operator.post(MUTATING[0]).status_code == 404, "operator mag testen; de indexer bestaat niet"
    assert operator.post(MUTATING[1]).status_code == 403
    assert admin.post(MUTATING[1]).status_code == 404


def test_muterende_routes_eisen_het_csrf_token(admin: Any, db: Any) -> None:
    add_indexer(db)
    BREAKERS.record("direct:demo", "auth_error")
    for path in MUTATING:
        assert admin.post(path, headers={"X-CSRF-Token": ""}).status_code == 403, path
    assert BREAKERS.snapshot()["direct:demo"]["waits_for_owner"]
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action LIKE 'indexer_engine.%%'") == 0


def test_get_wijzigt_niets(viewer: Any, db: Any, database_bytes: Any) -> None:
    add_indexer(db)
    viewer.get(BASE)  # sessiegebruik vooraf, zodat alleen de route zelf wordt vergeleken
    before = database_bytes(db)
    assert viewer.get(BASE).status_code == 200
    after = database_bytes(db)
    changed = [table for table in before if before[table] != after[table] and table != "sessions"]
    assert changed == []


def test_gezondheidstest_geeft_de_uitslag_en_schrijft_een_auditregel(operator: Any, db: Any,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    add_indexer(db)
    seen: list[dict[str, Any]] = []

    def fake(row: dict[str, Any]) -> tuple[str, HealthResult]:
        seen.append(row)
        return "probe", HealthResult("unavailable", "Bron niet beschikbaar (HTTP 503)", 12)

    monkeypatch.setattr(health, "check_row", fake)
    response = operator.post(MUTATING[0])
    assert response.status_code == 200
    assert response.json() == {"slug": "demo", "adapter": "probe", "status": "unavailable",
                               "message": "Bron niet beschikbaar (HTTP 503)", "latency_ms": 12}
    assert seen[0]["url"] == "https://indexer.example" and seen[0]["rate_per_min"] == 30
    row = db.fetchone("SELECT actor, target, detail FROM audit_log WHERE action='indexer_engine.health'")
    assert row["target"] == "indexer:demo" and row["detail"]["status"] == "unavailable"


def test_gezondheidstest_heeft_een_eigen_limiet_per_persoon(operator: Any, db: Any,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    add_indexer(db)
    monkeypatch.setattr(health, "check_row", lambda row: ("probe", HealthResult("ok")))
    codes = [operator.post(MUTATING[0]).status_code for _ in range(12)]
    assert codes == [200] * 10 + [429] * 2


def test_beheerder_zet_een_onderbreker_terug_met_auditregel(admin: Any, db: Any) -> None:
    BREAKERS.record("direct:demo", "challenge_required")
    assert admin.get(BASE).json()["breakers"]["direct:demo"]["waits_for_owner"] is True
    response = admin.post(MUTATING[1])
    assert response.status_code == 200 and response.json() == {"source_id": "direct:demo", "state": "closed"}
    assert admin.get(BASE).json()["breakers"] == {}
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='indexer_engine.breaker_reset' "
                     "AND target='direct:demo'") == 1


def test_routes_staan_nog_niet_in_de_openapi_export(app: Any) -> None:
    """Bewust: de export is een gedeeld bestand en wordt in golf 2 door één schrijver bijgewerkt."""
    assert not [path for path in app.openapi()["paths"] if path.startswith(BASE)]
