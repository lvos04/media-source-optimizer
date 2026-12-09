"""Routes onder ``/api/v1/definitions`` met de echte opslag (``system_state``): rollen, droge keuring, een ronde
door een beheerder, vrijgeven, doorzetten, terugdraaien en de periodieke taak. Vereist PostgreSQL (CI-kernproef)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from mso.features.indexer_definitions import api, updater

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie" / "yaml"
GELDIG = (VECTOREN / "def_geldig.yaml").read_text(encoding="utf-8")
ID = "mso-testlab-html"
HERKOMST = {"source": "eigen/testlab", "version": "1", "retrieved": "2026-12-01", "license": "GPL-3.0-or-later",
            "modified": False}


def ronde(versie: int, tekst: str, serial: int) -> dict[str, Any]:
    manifest = json.dumps({"register": "eigen", "serial": serial, "definitions": [
        {"id": ID, "version": versie, "sha256": hashlib.sha256(tekst.encode()).hexdigest(), "provenance": HERKOMST}]})
    return {"register": "eigen", "manifest": manifest, "sha256": hashlib.sha256(manifest.encode()).hexdigest(),
            "files": {ID: tekst}}


def test_rollen_en_droge_keuring(admin: Any, operator: Any, viewer: Any, client: Any) -> None:
    assert client.get("/api/v1/definitions").status_code == 401
    leeg = viewer.get("/api/v1/definitions").json()
    assert leeg["items"] == [] and leeg["budgets"]["definitie"]["MAX_BYTES"] > 0 and leeg["registers"] == {}
    assert viewer.post("/api/v1/definitions/validate", json={"content": GELDIG}).status_code == 403
    assert operator.post("/api/v1/definitions/rounds", json=ronde(1, GELDIG, 1)).status_code == 403
    goed = operator.post("/api/v1/definitions/validate", json={"content": GELDIG}).json()
    assert goed["valid"] is True and goed["id"] == ID and goed["hosts"] == ["indexer.testlab.invalid"]
    for naam, reden in (("def_script.yaml", "script"), ("alias_bom.yaml", "alias"),
                        ("def_challenge.yaml", "challenge")):
        uit = operator.post("/api/v1/definitions/validate", json={"content": (VECTOREN / naam).read_text()}).json()
        assert uit["valid"] is False and uit["reason"] == reden
    assert viewer.get("/api/v1/definitions").json()["items"] == []        # keuren slaat niets op
    assert viewer.get(f"/api/v1/definitions/{ID}").status_code == 404
    assert "/api/v1/definitions" not in admin.get("/api/openapi.json").text


def test_ronde_uitrol_vrijgeven_en_terugdraaien(admin: Any, viewer: Any, db: Any) -> None:
    assert api._due() is False
    uit = admin.post("/api/v1/definitions/rounds", json=ronde(1, GELDIG, 1))
    assert uit.status_code == 200 and uit.json()["staged"] == [ID] and api._due() is True
    geknoeid = ronde(2, GELDIG, 2) | {"sha256": "0" * 64}
    fout = admin.post("/api/v1/definitions/rounds", json=geknoeid)
    assert fout.status_code == 422 and fout.json()["detail"]["reason"] == "overzicht"
    for stand in ("canary", "actief"):
        assert admin.post(f"/api/v1/definitions/{ID}/versions/1/promote").json()["state"] == stand
    assert admin.post(f"/api/v1/definitions/{ID}/versions/1/promote").status_code == 404
    assert updater.MANAGER.definition_for(ID).version == 1

    ander = GELDIG.replace("https://indexer.testlab.invalid/", "https://elders.testlab.invalid/")
    uit = admin.post("/api/v1/definitions/rounds", json=ronde(2, ander, 2)).json()
    assert uit["quarantined"] == [{"id": ID, "reason": "verdachte_wijziging: links"}]
    assert viewer.post(f"/api/v1/definitions/{ID}/versions/2/release").status_code == 403
    assert admin.post(f"/api/v1/definitions/{ID}/versions/2/release").json()["state"] == "staged"
    for _ in range(2):
        admin.post(f"/api/v1/definitions/{ID}/versions/2/promote")
    beeld = viewer.get(f"/api/v1/definitions/{ID}").json()
    assert [(v["version"], v["state"]) for v in beeld["versions"]] == [(2, "actief"), (1, "vorige")]
    assert beeld["versions"][0]["content"] == ander and beeld["versions"][0]["changes"] == ["links.0"]
    terug = admin.post(f"/api/v1/definitions/{ID}/rollback", json={"reason": "verkeerde titels"}).json()
    assert [(v["version"], v["state"]) for v in terug["versions"]] == [(2, "quarantaine"), (1, "actief")]
    assert admin.post(f"/api/v1/definitions/{ID}/rollback", json={"reason": "nog eens"}).status_code == 404
    acties = [r["action"] for r in db.fetchall("SELECT action FROM audit_log WHERE action LIKE %s", ("definition.%",))]
    assert {"definition.staged", "definition.round_rejected", "definition.released",
            "definition.rollback"} <= set(acties)

    script = (VECTOREN / "def_script.yaml").read_text()
    kwaad = admin.post("/api/v1/definitions/rounds", json=ronde(3, script, 3)).json()
    assert kwaad["quarantined"][0]["reason"].startswith("script")
    assert admin.post(f"/api/v1/definitions/{ID}/versions/3/release").status_code == 409
    assert updater.MANAGER.definition_for(ID).version == 1               # een defecte update raakt de werkende niet


def test_registers_en_periodieke_taak(admin: Any, viewer: Any, monkeypatch: Any) -> None:
    adres = "https://register.testlab.invalid/overzicht.json"
    assert admin.put("/api/v1/definitions/registers/eigen", json={"url": "http://x.invalid/o.json"}).status_code == 422
    assert admin.put("/api/v1/definitions/registers/eigen", json={"url": adres, "pin": "a" * 64}).json() == {
        "register": "eigen", "url": adres, "pin_set": True}
    register = viewer.get("/api/v1/definitions").json()["registers"]["eigen"]
    assert register["pin_set"] is True and "pin" not in register
    gezien: list[int] = []
    monkeypatch.setattr(updater.MANAGER, "check_registers", lambda: gezien.append(1) or [
        {"register": "eigen", "status": "ongewijzigd", "report": {"x": 1}}])
    uit = api.run_job(None)                                               # type: ignore[arg-type]
    assert uit == {"registers": [{"register": "eigen", "status": "ongewijzigd"}], "transitions": []} and gezien == [1]
    from mso import state
    state.set_state("paused", True)
    assert api.run_job(None) == {"skipped": "pauze of noodrem"} and gezien == [1]   # type: ignore[arg-type]
