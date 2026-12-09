"""De inbox "Wacht op jou" (architectuur §5.5) en de routes onder ``/api/v1/indexer-autopilot``: items uit de
ontdekking (account, sleutel, betaling, voorwaarden) naast verzoeken van het onderhoud, met goedkeuren, wegzetten en
sluimeren; rollen per route. Zonder database: de routes draaien op een motor met geheugenopslag."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_indexer_autopilot_engine import Lab, kandidaat

from mso import auth
from mso.features.indexer_autopilot import api
from mso.security import limiter

URL = "/api/v1/indexer-autopilot"


def item(lab: Lab, nr: int, kind: str, cid: str = "bron", klasse: str = "K2") -> str:
    lab.ports.inbox.append({"id": nr, "catalog_id": cid, "kind": kind, "label": cid.capitalize(),
                            "access_class": klasse, "title": f"{kind} voor {cid}", "ask": "vraag", "why": "waarom",
                            "yields": "opbrengst", "if_ignored": "niets", "created_at": lab.nu})
    return f"d-{nr}"


@pytest.fixture()
def lab() -> Lab:
    return Lab()


# ------------------------------------------------------------------ inbox
def test_inbox_toont_wat_alleen_de_eigenaar_kan_doen(lab: Lab) -> None:
    for nr, kind in enumerate(("account_nodig", "sleutel_verlopen", "betaling_overwegen", "voorwaarden",
                               "keuze_nodig"), 1):
        item(lab, nr, kind, f"bron{nr}")
    inbox = lab.ap.inbox()
    assert inbox["count"] == 5 and inbox["hidden"] == 0
    assert [i["requires"] for i in inbox["items"]] == ["account", "api_key", "betaling", "voorwaarden", "keuze"]
    eerste = inbox["items"][0]
    assert eerste["item_id"] == "d-1" and eerste["source"] == "ontdekking" and eerste["needs_secret"] is True
    assert eerste["slug"] == "bron1" and eerste["can_approve"] is True
    assert lab.ap.status()["pending_inbox_count"] == 5


def test_keuze_voorwaarden_en_betaling_goedkeuren_legt_de_keuze_van_de_eigenaar_vast(lab: Lab) -> None:
    ids = [item(lab, nr, kind, f"bron{nr}") for nr, kind in enumerate(("keuze_nodig", "voorwaarden",
                                                                      "betaling_overwegen"), 1)]
    for item_id in ids:
        uit = lab.ap.decide_inbox(item_id, "approve", "beheerder")
        assert uit == {"item_id": item_id, "decision": "approve", "status": "goedgekeurd", "snooze_until": None}
    assert lab.ports.calls == [("choose", f"bron{n}", "beheerder") for n in (1, 2, 3)]   # MSO betaalt zelf nooit
    assert lab.ap.inbox()["count"] == 0
    assert ("beheerder", "indexer_autopilot.inbox", "bron1") in lab.audit


def test_account_en_sleutel_vragen_de_sleutel_van_de_eigenaar(lab: Lab) -> None:
    item_id = item(lab, 1, "account_nodig")
    with pytest.raises(HTTPException) as fout:
        lab.ap.decide_inbox(item_id, "approve", "beheerder")
    assert fout.value.status_code == 422 and lab.ports.calls == [] and lab.ap.inbox()["count"] == 1
    lab.ap.decide_inbox(item_id, "approve", "beheerder", secret="abc123")
    assert lab.ports.calls == [("secret", "bron", "beheerder")]
    assert not any("abc123" in str(regel) for regel in lab.audit)          # de sleutel komt nooit in de audit


def test_quarantaine_goedkeuren_zet_de_bron_terug_naar_proef(lab: Lab) -> None:
    lab.ap.decide_inbox(item(lab, 1, "quarantaine_beoordelen"), "approve", "beheerder")
    assert lab.ports.calls == [("reactivate", "bron", "beheerder")]


@pytest.mark.parametrize(("kind", "klasse"), [("challenge_gevraagd", "K2"), ("keuze_nodig", "K8"),
                                              ("account_nodig", "K8")])
def test_challenge_en_k8_zijn_nooit_goed_te_keuren(lab: Lab, kind: str, klasse: str) -> None:
    item_id = item(lab, 1, kind, klasse=klasse)
    assert lab.ap.inbox()["items"][0]["can_approve"] is False
    with pytest.raises(HTTPException) as fout:
        lab.ap.decide_inbox(item_id, "approve", "beheerder", secret="abc")
    assert fout.value.status_code == 409 and lab.ports.calls == []
    lab.ap.decide_inbox(item_id, "dismiss", "beheerder")                   # wegzetten kan altijd
    assert lab.ap.inbox() == {"count": 0, "hidden": 1, "items": []}


def test_sluimeren_verbergt_tot_het_moment_voorbij_is(lab: Lab) -> None:
    item_id = item(lab, 1, "betaling_overwegen")
    uit = lab.ap.decide_inbox(item_id, "snooze", "beheerder", snooze_hours=48)
    assert uit["status"] == "gesluimerd" and uit["snooze_until"] == lab.nu + timedelta(hours=48)
    assert lab.ap.inbox()["count"] == 0 and lab.ap.inbox()["hidden"] == 1 and lab.ports.calls == []
    lab.later(hours=47)
    assert lab.ap.inbox()["count"] == 0
    lab.later(hours=2)
    assert lab.ap.inbox()["count"] == 1
    lab.ap.decide_inbox(item_id, "dismiss", "beheerder")                   # een gesluimerd item is nog te beslissen
    assert lab.ap.inbox()["count"] == 0


def test_wegzetten_wijzigt_niets_bij_de_bron_en_onbekend_item_bestaat_niet(lab: Lab) -> None:
    lab.ap.decide_inbox(item(lab, 1, "voorwaarden"), "dismiss", "beheerder")
    assert lab.ports.calls == [] and lab.ap.inbox()["count"] == 0
    for onbekend in ("d-99", "a-99", "x"):
        with pytest.raises(HTTPException) as fout:
            lab.ap.decide_inbox(onbekend, "approve", "beheerder")
        assert fout.value.status_code == 404


def test_goedkeuren_is_geblokkeerd_in_alleen_lezen_en_bij_noodstop(lab: Lab) -> None:
    item_id = item(lab, 1, "keuze_nodig")
    for rem in ("read_only", "stopped"):
        lab.flags.update(read_only=False, stopped=False)
        lab.flags[rem] = True
        with pytest.raises(HTTPException) as fout:
            lab.ap.decide_inbox(item_id, "approve", "beheerder")
        assert fout.value.status_code == 409
    assert lab.ports.calls == [] and lab.ap.inbox()["count"] == 1


def test_verzoek_van_het_onderhoud_en_item_uit_de_ontdekking_staan_naast_elkaar() -> None:
    lab = Lab("toestemming_nodig")
    lab.ports.catalog = {"betaald": kandidaat("betaald", "K4", approved=True)}
    item(lab, 7, "account_nodig")
    lab.ronde()
    inbox = lab.ap.inbox()
    assert [(i["item_id"], i["source"], i["requires"]) for i in inbox["items"]] == [
        ("d-7", "ontdekking", "account"), ("a-1", "onderhoud", "toestemming")]
    lab.ap.decide_inbox("a-1", "snooze", "beheerder")
    assert [i["item_id"] for i in lab.ap.inbox()["items"]] == ["d-7"]
    assert lab.acties()[0]["status"] == "wacht_op_toestemming"             # sluimeren beslist niets


# ------------------------------------------------------------------ routes en rollen
class Web:
    def __init__(self, lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
        self.lab, self.role, self.saved = lab, "admin", {}
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[auth.current_principal] = self._principal
        monkeypatch.setattr(api, "AUTOPILOT", lab.ap)
        monkeypatch.setattr(api.sr, "put", self._put)
        monkeypatch.setattr(api, "audit", lambda *a, **kw: lab.audit.append((a[0], a[1], "")))
        limiter.reset()
        self.client = TestClient(app)

    def _principal(self) -> auth.Principal:
        if self.role == "niemand":
            raise HTTPException(401, detail="Niet ingelogd")
        return auth.Principal(username=self.role, role=self.role)

    def _put(self, values: dict[str, Any], actor: str) -> dict[str, tuple[Any, Any]]:
        self.saved = values
        changes = {}
        for key, new in values.items():
            short = key.removeprefix(api.settings.PREFIX)
            changes[key] = (self.lab.cfg[short], new)
            self.lab.cfg[short] = new
        return changes

    def call(self, role: str, method: str, path: str, **kw: Any) -> Any:
        self.role = role
        return self.client.request(method, URL + path, **kw)


@pytest.fixture()
def web(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Web:
    lab.bron("alfa")
    lab.bron("beta")
    return Web(lab, monkeypatch)


def test_router_heeft_precies_de_afgesproken_routes() -> None:
    routes = sorted((next(iter(r.methods)), r.path) for r in api.router.routes)
    assert routes == sorted((m, URL + p) for m, p in [
        ("GET", "/status"), ("POST", "/settings"), ("POST", "/run-cycle"), ("GET", "/actions"),
        ("POST", "/actions/{action_id}/rollback"), ("GET", "/inbox"), ("POST", "/inbox/{item_id}/decide"),
        ("POST", "/overrides/{indexer_slug}")])
    assert api.router.prefix == URL and api.router.tags == ["indexer-autopilot"]
    assert api.router.include_in_schema is False


def test_rollen_per_route(web: Web) -> None:
    lezen = [("GET", "/status"), ("GET", "/actions"), ("GET", "/inbox")]
    operator = [("POST", "/run-cycle", {}), ("POST", "/overrides/alfa", {"locked": True, "reason": "zelf"})]
    beheerder = [("POST", "/settings", {"mode": "advies"}), ("POST", "/actions/1/rollback", {"reason": "x"}),
                 ("POST", "/inbox/d-1/decide", {"decision": "dismiss"})]
    for method, path in lezen:
        assert web.call("niemand", method, path).status_code == 401
        assert web.call("viewer", method, path).status_code == 200
    for method, path, body in operator:
        assert web.call("viewer", method, path, json=body).status_code == 403
        assert web.call("operator", method, path, json=body).status_code == 200
    for method, path, body in beheerder:
        assert web.call("operator", method, path, json=body).status_code == 403
        assert web.call("admin", method, path, json=body).status_code in (200, 404)   # 404: het item bestaat niet


def test_status_en_instellingen(web: Web) -> None:
    status = web.call("viewer", "GET", "/status").json()
    assert {"auto_manage_indexers", "auto_manage_free_indexers", "mode", "emergency_stop", "last_cycle_at",
            "cooldown_active", "pending_inbox_count", "recent_actions_count"} <= set(status)
    uit = web.call("admin", "POST", "/settings", json={"auto_manage_indexers": False, "mode": "toestemming_nodig",
                                                       "cooldown_min": 30, "window_h": 12})
    assert uit.status_code == 200 and uit.json()["mode"] == "toestemming_nodig"
    assert uit.json()["auto_manage_indexers"] is False and uit.json()["settings"]["cooldown_min"] == 30
    assert web.saved == {"indexer_autopilot.auto_manage_indexers": False, "indexer_autopilot.mode":
                         "toestemming_nodig", "indexer_autopilot.cooldown_min": 30, "indexer_autopilot.window_h": 12}
    assert ("admin", "indexer_autopilot.settings", "") in web.lab.audit
    assert web.call("admin", "POST", "/settings", json={"mode": "alles_mag"}).status_code == 422
    assert web.call("admin", "POST", "/settings", json={"onbekend": 1}).status_code == 422


def test_cyclus_droogloop_is_de_standaard_en_echte_cyclus_wijzigt(web: Web) -> None:
    web.lab.storing("alfa", uren=30)
    droog = web.call("operator", "POST", "/run-cycle").json()
    assert droog["dry_run"] is True and droog["results"][0]["outcome"] == "uitvoeren"
    assert web.lab.ports.rows["alfa"]["enabled"] is True
    assert web.call("viewer", "GET", "/actions").json() == {"items": [], "count": 0}
    echt = web.call("operator", "POST", "/run-cycle", json={"dry_run": False}).json()
    assert echt["dry_run"] is False and echt["counts"] == {"uitgevoerd": 1}
    assert web.lab.ports.rows["alfa"]["enabled"] is False
    acties = web.call("viewer", "GET", "/actions").json()
    assert acties["count"] == 1
    actie = acties["items"][0]
    assert actie["kind"] == "uitschakelen" and actie["status"] == "uitgevoerd" and actie["reason"]
    assert actie["rollback_status"] == "mogelijk"

    terug = web.call("admin", "POST", f"/actions/{actie['id']}/rollback", json={"reason": "toch houden"})
    assert terug.status_code == 200 and terug.json()["rollback_status"] == "teruggedraaid"
    assert web.lab.ports.rows["alfa"]["enabled"] is True
    assert web.call("admin", "POST", f"/actions/{actie['id']}/rollback", json={"reason": "x"}).status_code == 409
    assert web.call("admin", "POST", f"/actions/{actie['id']}/rollback", json={}).status_code == 422


def test_handmatige_keuze_en_inbox_via_de_routes(web: Web) -> None:
    slot = web.call("operator", "POST", "/overrides/alfa", json={"locked": True, "reason": "zelf beheren"}).json()
    assert slot["manual_override"] is True and slot["override_by"] == "operator"
    web.lab.storing("alfa", uren=30)
    uit = web.call("operator", "POST", "/run-cycle", json={"dry_run": False}).json()
    assert uit["results"][0]["outcome"] == "overgeslagen" and web.lab.ports.rows["alfa"]["enabled"] is True
    assert web.call("operator", "POST", "/overrides/alfa", json={"locked": False}).json()["manual_override"] is False

    item_id = item(web.lab, 3, "voorwaarden")
    assert web.call("viewer", "GET", "/inbox").json()["count"] == 1
    assert web.call("admin", "POST", f"/inbox/{item_id}/decide", json={"decision": "later"}).status_code == 422
    sluimer = web.call("admin", "POST", f"/inbox/{item_id}/decide", json={"decision": "snooze", "snooze_hours": 2})
    assert sluimer.status_code == 200 and web.call("viewer", "GET", "/inbox").json()["count"] == 0
    goed = web.call("admin", "POST", f"/inbox/{item_id}/decide", json={"decision": "approve"})
    assert goed.status_code == 200 and web.lab.ports.calls[-1] == ("choose", "bron", "admin")


def test_noodstop_via_de_routes(web: Web) -> None:
    web.lab.storing("alfa", uren=2)
    actie = web.call("operator", "POST", "/run-cycle", json={"dry_run": False}).json()["results"][0]
    web.lab.flags["stopped"] = True
    assert web.call("viewer", "GET", "/status").json()["emergency_stop"] is True
    geweigerd = web.call("admin", "POST", f"/actions/{actie['action_id']}/rollback", json={"reason": "x"})
    assert geweigerd.status_code == 409 and "noodstop" in geweigerd.json()["detail"]
