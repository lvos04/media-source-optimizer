"""De onderhoudscyclus (architectuur §12): vier modi, tijdelijke storing tegenover permanente uitval, afkoeling,
handmatige keuze, alleen-lezen en noodstop, hertesten en heractiveren, quotum, activeren uit de ontdekking (K8 en
betaald), definities, overlap, onveilige resultaten en het experiment met automatische terugdraai.
Zonder database: opslag in het geheugen, een nep-koppeling, een verzetbare klok en een nep-audit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from mso.features.indexer_autopilot import settings
from mso.features.indexer_autopilot.engine import DEFINITIONS, ORDER, Autopilot
from mso.features.indexer_autopilot.store import MemoryStore

GEZOND = {"n": 100, "failures": 2, "failing_since": None}


class Koppeling:
    """Nep voor registry, ontdekking, scores en definities; houdt bij wat er werkelijk gewijzigd is."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.catalog: dict[str, dict[str, Any]] = {}
        self.stale: list[dict[str, Any]] = []
        self.inbox: list[dict[str, Any]] = []
        self.probe_ok = True
        self.calls: list[tuple[Any, ...]] = []
        self.fail_writes = False

    def indexers(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows.values()]

    def set_enabled(self, slug: str, enabled: bool) -> None:
        if self.fail_writes:
            raise RuntimeError("database onbereikbaar")
        self.rows[slug]["enabled"] = enabled
        self.calls.append(("set_enabled", slug, enabled))

    def probe(self, slug: str) -> bool:
        self.calls.append(("probe", slug))
        return self.probe_ok

    def candidates(self) -> list[dict[str, Any]]:
        return [dict(c) for c in self.catalog.values()]

    def activate(self, catalog_id: str, actor: str) -> None:
        self.calls.append(("activate", catalog_id, actor))

    def deactivate(self, catalog_id: str, actor: str, reason: str) -> None:
        self.calls.append(("deactivate", catalog_id, actor))

    def stale_definitions(self) -> list[dict[str, Any]]:
        return self.stale

    def trigger_definition_update(self, actor: str) -> None:
        self.calls.append(("definitions", actor))

    def discovery_inbox(self) -> list[dict[str, Any]]:
        return [dict(i) for i in self.inbox]

    def choose(self, catalog_id: str, actor: str) -> None:
        self.calls.append(("choose", catalog_id, actor))

    def set_secret(self, catalog_id: str, value: str, actor: str) -> None:
        self.calls.append(("secret", catalog_id, actor))

    def reactivate(self, catalog_id: str, actor: str) -> None:
        self.calls.append(("reactivate", catalog_id, actor))

    def writes(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] != "probe"]


class Lab:
    def __init__(self, mode: str = "automatisch_veilig", **cfg: Any) -> None:
        self.nu = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
        self.cfg = {k: settings.sr.REGISTRY[settings.PREFIX + k].default for k in settings.KEYS}
        self.cfg.update(mode=mode, auto_manage_indexers=True, auto_manage_free_indexers=True, **cfg)
        self.flags = {"read_only": False, "stopped": False}
        self.audit: list[tuple[str, str, str]] = []
        self.ports, self.store = Koppeling(), MemoryStore()
        self.ap = Autopilot(self.store, self.ports, cfg=lambda: self.cfg, flags=lambda: self.flags,
                            audit=lambda actor, action, summary, target, detail: self.audit.append(
                                (actor, action, target)), clock=lambda: self.nu)

    def bron(self, slug: str = "alfa", *, protocol: str = "usenet", enabled: bool = True, score: float | None = None,
             **kw: Any) -> dict[str, Any]:
        self.ports.rows[slug] = {"slug": slug, "label": slug, "protocol": protocol, "enabled": enabled,
                                 "health": dict(GEZOND), "quota": {"used": 0, "limit": 0}, "score": score,
                                 "unsafe": None, "overlap_key": None, **kw}
        return self.ports.rows[slug]

    def storing(self, slug: str, uren: float | None, n: int = 100, failures: int = 80) -> None:
        self.ports.rows[slug]["health"] = {
            "n": n, "failures": failures, "failing_since": None if uren is None else self.nu - timedelta(hours=uren)}

    def later(self, **kw: float) -> None:
        self.nu += timedelta(**kw)

    def ronde(self, **kw: Any) -> dict[str, Any]:
        return self.ap.run_cycle("test", **kw)

    def uitkomsten(self, uit: dict[str, Any]) -> list[tuple[str, str, str]]:
        return [(r["slug"], r["kind"], r["outcome"]) for r in uit["results"]]

    def acties(self, *statuses: str) -> list[dict[str, Any]]:
        return self.store.actions(500, statuses or None)


@pytest.fixture()
def lab() -> Lab:
    lab = Lab()
    lab.bron("alfa")
    lab.bron("beta")
    return lab


# ------------------------------------------------------------------ tijdelijke storing tegenover permanente uitval
def test_gezonde_bronnen_leveren_geen_beslissing(lab: Lab) -> None:
    uit = lab.ronde()
    assert uit["results"] == [] and lab.acties() == [] and lab.ports.calls == []
    assert lab.store.last_cycle()["summary"] == {"indexers": 2}


def test_tijdelijke_storing_ontziet_maar_schakelt_niet_uit(lab: Lab) -> None:
    lab.storing("alfa", uren=2)
    uit = lab.ronde()
    assert lab.uitkomsten(uit) == [("alfa", "ontzien", "uitgevoerd")]
    assert lab.ports.rows["alfa"]["enabled"] is True and lab.ports.writes() == []
    hints = lab.ap.search_hints()["alfa"]
    assert hints == {"priority": None, "spared": True, "off": False}
    actie = lab.acties()[0]
    assert actie["rollback_status"] == "mogelijk" and actie["snapshot"] == {"spared_until": None}
    assert actie["evidence"]["oordeel"] == "tijdelijk" and "tijdelijke storing" in actie["reason"]
    assert ("test", "indexer_autopilot.applied", "alfa") in lab.audit


def test_permanente_uitval_schakelt_uit_met_momentopname(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    uit = lab.ronde()
    assert lab.uitkomsten(uit) == [("alfa", "uitschakelen", "uitgevoerd")]
    assert lab.ports.rows["alfa"]["enabled"] is False
    st = lab.store.state("alfa")
    assert st["status"] == "uit" and st["expected_enabled"] is False and st["next_retest_at"] > lab.nu
    assert lab.acties()[0]["snapshot"] == {"status": "normaal"}
    assert lab.ap.search_hints()["alfa"]["off"] is True


def test_te_weinig_metingen_verandert_niets(lab: Lab) -> None:
    lab.storing("alfa", uren=200, n=9, failures=9)
    assert lab.ronde()["results"] == [] and lab.ports.rows["alfa"]["enabled"] is True


def test_laatste_werkende_bron_van_een_protocol_blijft_aan(lab: Lab) -> None:
    lab.bron("torrents", protocol="torrent")
    lab.storing("torrents", uren=100)
    uit = lab.ronde()
    assert lab.uitkomsten(uit) == [("torrents", "uitschakelen", "overgeslagen")]
    assert "laatste werkende bron" in uit["results"][0]["reason"]
    assert lab.ports.rows["torrents"]["enabled"] is True and lab.acties() == []


# ------------------------------------------------------------------ afkoeling voorkomt fladderen
def test_afkoeling_voorkomt_fladderen_bij_incidentele_storingen(lab: Lab) -> None:
    lab.storing("alfa", uren=2)
    lab.ronde()
    for _ in range(6):  # elk kwartier wisselt de meting tussen goed en slecht
        lab.later(minutes=15)
        lab.ports.rows["alfa"]["health"] = dict(GEZOND)
        assert lab.ronde()["results"] == []
        lab.later(minutes=15)
        lab.storing("alfa", uren=30)  # zelfs een "permanent" oordeel wacht op de afkoeling
        uit = lab.ronde()
        if lab.nu < datetime(2026, 12, 9, 14, 0, tzinfo=UTC):
            assert lab.uitkomsten(uit) == [("alfa", "uitschakelen", "overgeslagen")]
            assert "afkoeling" in uit["results"][0]["reason"]
    assert len(lab.acties("uitgevoerd")) == 2  # ontzien, en één keer uitschakelen ná de afkoeling: geen omslaan
    assert [c for c in lab.ports.writes()] == [("set_enabled", "alfa", False)]


def test_wijzigingsvenster_begrenst_het_aantal_wijzigingen_per_bron(lab: Lab) -> None:
    lab.cfg.update(cooldown_min=1, max_changes_per_window=2)
    for _ in range(4):
        lab.storing("alfa", uren=2)
        lab.ronde()
        lab.later(minutes=5)
    assert len(lab.acties("uitgevoerd")) == 2
    uit = lab.ronde()
    assert "maximum aantal wijzigingen" in uit["results"][0]["reason"]
    lab.later(hours=24)
    lab.storing("alfa", uren=2)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "ontzien", "uitgevoerd")]  # het venster is voorbij


# ------------------------------------------------------------------ de vier modi
def test_modus_alleen_lezen_legt_niets_vast_en_wijzigt_niets() -> None:
    lab = Lab("alleen_lezen")
    lab.bron("alfa")
    lab.bron("beta")
    lab.storing("alfa", uren=30)
    uit = lab.ronde()
    assert lab.uitkomsten(uit) == [("alfa", "uitschakelen", "waargenomen")]
    assert lab.acties() == [] and lab.ports.calls == [] and lab.ports.rows["alfa"]["enabled"] is True


def test_modus_advies_legt_vast_maar_voert_niet_uit() -> None:
    lab = Lab("advies")
    lab.bron("alfa")
    lab.bron("beta")
    lab.storing("alfa", uren=30)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "advies")]
    assert lab.ports.calls == [] and lab.acties()[0]["status"] == "advies"
    assert lab.ap.inbox()["count"] == 0                       # advies vraagt niets van de eigenaar
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "overgeslagen")]  # geen tweede zelfde advies
    assert len(lab.acties()) == 1


def test_modus_toestemming_nodig_wacht_op_de_eigenaar() -> None:
    lab = Lab("toestemming_nodig")
    lab.bron("alfa")
    lab.bron("beta")
    lab.storing("alfa", uren=30)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "wacht_op_toestemming")]
    assert lab.ports.calls == []
    inbox = lab.ap.inbox()
    assert inbox["count"] == 1 and inbox["items"][0]["requires"] == "toestemming"
    item = inbox["items"][0]["item_id"]
    lab.later(hours=30)
    assert lab.ronde()["results"][0]["outcome"] == "overgeslagen"   # één verzoek, ook na het venster
    lab.ap.decide_inbox(item, "approve", "beheerder")
    assert lab.ports.rows["alfa"]["enabled"] is False
    actie = lab.acties()[0]
    assert actie["status"] == "uitgevoerd" and actie["decided_by"] == "beheerder"
    assert lab.ap.inbox()["count"] == 0


def test_modus_automatisch_veilig_voert_alleen_veilige_handelingen_uit(lab: Lab) -> None:
    lab.bron("gamma", overlap_key="zelfde.example")
    lab.bron("delta", overlap_key="zelfde.example", score=0.9)
    lab.storing("alfa", uren=30)
    uit = lab.uitkomsten(lab.ronde())
    assert ("alfa", "uitschakelen", "uitgevoerd") in uit
    assert ("gamma", "overlap", "advies") in uit              # overlap is alleen herkennen: nooit zelf uitzetten
    assert lab.ports.rows["gamma"]["enabled"] is True
    overlap = next(a for a in lab.acties() if a["kind"] == "overlap")
    assert overlap["evidence"]["overlapt_met"] == "delta"
    with pytest.raises(HTTPException) as fout:
        lab.ap.decide_action(overlap["id"], "approve", "beheerder")
    assert fout.value.status_code == 409


def test_zonder_hoofdschakelaar_hooguit_advies(lab: Lab) -> None:
    lab.cfg["auto_manage_indexers"] = False
    lab.storing("alfa", uren=30)
    uit = lab.ronde()
    assert uit["effective_mode"] == "advies" and lab.uitkomsten(uit) == [("alfa", "uitschakelen", "advies")]
    assert lab.ports.calls == []


def test_droogloop_legt_niets_vast_en_wijzigt_niets(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    uit = lab.ronde(dry_run=True)
    assert uit["dry_run"] is True and lab.uitkomsten(uit) == [("alfa", "uitschakelen", "uitvoeren")]
    assert lab.acties() == [] and lab.ports.calls == [] and lab.store.last_cycle() is None
    assert lab.store.states() == [] and lab.audit == []


# ------------------------------------------------------------------ handmatige keuze
def test_handmatige_keuze_blokkeert_elke_automatische_wijziging(lab: Lab) -> None:
    lab.ap.set_override("alfa", True, "ik houd deze zelf bij", "eigenaar")
    lab.storing("alfa", uren=30)
    uit = lab.ronde()
    assert lab.uitkomsten(uit) == [("alfa", "uitschakelen", "overgeslagen")]
    assert "handmatige keuze" in uit["results"][0]["reason"]
    assert lab.ports.rows["alfa"]["enabled"] is True and lab.acties() == [] and lab.ports.calls == []
    assert lab.ap.status()["overrides"] == ["alfa"]

    lab.ap.set_override("alfa", False, "", "eigenaar")
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "uitgevoerd")]


def test_buiten_mso_om_weer_aangezet_geldt_als_handmatige_keuze(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    lab.ronde()
    assert lab.ports.rows["alfa"]["enabled"] is False
    lab.ports.rows["alfa"]["enabled"] = True            # de eigenaar zet de bron zelf weer aan
    lab.later(hours=5)
    uit = lab.uitkomsten(lab.ronde())
    assert uit == [("alfa", "handmatige_keuze", "vergrendeld"), ("alfa", "uitschakelen", "overgeslagen")]
    st = lab.store.state("alfa")
    assert st["manual_override"] is True and st["status"] == "normaal"
    assert lab.ports.rows["alfa"]["enabled"] is True and lab.ports.writes() == [("set_enabled", "alfa", False)]


def test_onveilige_bron_met_handmatige_keuze_wordt_alleen_gemeld(lab: Lab) -> None:
    lab.ap.set_override("alfa", True, "eigen keuze", "eigenaar")
    lab.ports.rows["alfa"]["unsafe"] = "40 % verdachte resultaten"
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "blokkeren", "advies")]
    assert lab.ports.rows["alfa"]["enabled"] is True and lab.ports.calls == []


# ------------------------------------------------------------------ alleen-lezen stand en noodstop
@pytest.mark.parametrize("rem", ["read_only", "stopped"])
def test_alleen_lezen_en_noodstop_blokkeren_elke_mutatie(lab: Lab, rem: str) -> None:
    lab.storing("alfa", uren=2)
    lab.ronde()
    gedaan = lab.acties("uitgevoerd")[0]
    lab.later(hours=3)
    lab.storing("alfa", uren=40)
    lab.flags[rem] = True

    uit = lab.ronde()
    assert uit["effective_mode"] == ("alleen_lezen" if rem == "read_only" else "advies")
    assert lab.ports.rows["alfa"]["enabled"] is True and lab.ports.writes() == []
    assert lab.acties("uitgevoerd") == [gedaan]
    with pytest.raises(HTTPException) as fout:          # ook terugdraaien is een mutatie
        lab.ap.rollback(gedaan["id"], "beheerder", "toch niet")
    assert fout.value.status_code == 409 and "niets gewijzigd" in fout.value.detail
    assert lab.store.action(gedaan["id"])["status"] == "uitgevoerd"
    assert lab.ap.status()["emergency_stop"] is (rem == "stopped")


def test_noodstop_blokkeert_goedkeuren_maar_niet_afwijzen() -> None:
    lab = Lab("toestemming_nodig")
    lab.bron("alfa")
    lab.bron("beta")
    lab.storing("alfa", uren=30)
    lab.flags["stopped"] = True
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "wacht_op_toestemming")]  # voorstellen lopen door
    item = lab.ap.inbox()["items"][0]["item_id"]
    with pytest.raises(HTTPException) as fout:
        lab.ap.decide_inbox(item, "approve", "beheerder")
    assert fout.value.status_code == 409 and lab.ports.calls == []
    assert lab.ap.inbox()["count"] == 1                  # het verzoek blijft staan
    lab.ap.decide_inbox(item, "dismiss", "beheerder")
    assert lab.acties()[0]["status"] == "afgewezen" and lab.ap.inbox()["count"] == 0


# ------------------------------------------------------------------ hertesten en heractiveren
def test_herstelde_bron_wordt_na_goede_hertests_weer_aangezet(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    lab.ronde()
    assert lab.ronde()["results"] == []                  # hertest is nog niet aan de beurt
    lab.ports.probe_ok = False
    lab.later(minutes=61)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "hertesten", "mislukt")]
    lab.ports.probe_ok = True
    lab.later(minutes=61)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "hertesten", "goed")]   # één goede test is nog geen herstel
    assert lab.ports.rows["alfa"]["enabled"] is False
    lab.later(minutes=61)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "hertesten", "goed"), ("alfa", "heractiveren", "uitgevoerd")]
    assert lab.ports.rows["alfa"]["enabled"] is True
    st = lab.store.state("alfa")
    assert st["status"] == "normaal" and st["expected_enabled"] is True and st["ok_retests"] == 0


def test_mislukte_hertest_zet_de_teller_terug(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    lab.ronde()
    for goed in (True, False, True):
        lab.ports.probe_ok = goed
        lab.later(minutes=61)
        lab.ronde()
    assert lab.store.state("alfa")["ok_retests"] == 1 and lab.ports.rows["alfa"]["enabled"] is False


# ------------------------------------------------------------------ quotum
def test_quotumbewaking_ontziet_tot_middernacht(lab: Lab) -> None:
    lab.ports.rows["alfa"]["quota"] = {"used": 95, "limit": 100}
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "ontzien", "uitgevoerd")]
    assert lab.store.state("alfa")["spared_until"] == datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    lab.later(hours=6)
    assert lab.ronde()["results"] == []                  # al ontzien: geen tweede beslissing


# ------------------------------------------------------------------ activeren uit de ontdekking
def kandidaat(cid: str, klasse: str, *, approved: bool = False, ready: bool = True, **kw: Any) -> dict[str, Any]:
    return {"id": cid, "label": cid, "access_class": klasse, "approved": approved, "owner_disabled": False,
            "ready": ready, **kw}


def test_goedgekeurde_gratis_bronnen_worden_geactiveerd_en_k8_nooit(lab: Lab) -> None:
    lab.ports.catalog = {c["id"]: c for c in (
        kandidaat("open", "K1"), kandidaat("account", "K2", approved=True), kandidaat("ongekozen", "K2"),
        kandidaat("geblokkeerd", "K8", approved=True), kandidaat("uitnodiging", "K5", approved=True),
        kandidaat("prive", "K6", approved=True), kandidaat("nog-in-proef", "K1", ready=False),
        kandidaat("zelf-uitgezet", "K1", owner_disabled=True))}
    uit = lab.uitkomsten(lab.ronde())
    assert sorted(uit) == [("account", "activeren", "uitgevoerd"), ("open", "activeren", "uitgevoerd")]
    assert sorted(c[1] for c in lab.ports.calls if c[0] == "activate") == ["account", "open"]
    assert not any(a["slug"] == "geblokkeerd" for a in lab.acties())   # K8: zelfs geen advies


def test_betaalde_bron_nooit_zonder_toestemming(lab: Lab) -> None:
    lab.ports.catalog = {"betaald": kandidaat("betaald", "K4", approved=True),
                         "betaald-ongekozen": kandidaat("betaald-ongekozen", "K4")}
    assert lab.uitkomsten(lab.ronde()) == [("betaald", "activeren", "wacht_op_toestemming")]
    assert lab.ports.calls == []
    item = lab.ap.inbox()["items"][0]
    assert item["access_class"] == "K4" and item["requires"] == "toestemming"
    lab.ap.decide_inbox(item["item_id"], "approve", "beheerder")
    assert lab.ports.calls == [("activate", "betaald", "beheerder")]


def test_klasse_wordt_bij_uitvoeren_opnieuw_getoetst() -> None:
    lab = Lab("toestemming_nodig")
    lab.ports.catalog = {"open": kandidaat("open", "K1")}
    lab.ronde()
    lab.ports.catalog["open"]["access_class"] = "K8"     # intussen geblokkeerd (challenge, licentie)
    with pytest.raises(HTTPException) as fout:
        lab.ap.decide_inbox(lab.ap.inbox()["items"][0]["item_id"], "approve", "beheerder")
    assert fout.value.status_code == 409 and lab.ports.calls == []
    assert lab.acties()[0]["status"] == "mislukt"


def test_zonder_voorkeur_voor_gratis_bronnen_wordt_niets_geactiveerd(lab: Lab) -> None:
    lab.cfg["auto_manage_free_indexers"] = False
    lab.ports.catalog = {"open": kandidaat("open", "K1")}
    assert lab.ronde()["results"] == [] and lab.ports.calls == []


# ------------------------------------------------------------------ definities en onveilige resultaten
def test_verouderde_definities_starten_de_updater_een_keer(lab: Lab) -> None:
    lab.ports.stale = [{"id": "def-a", "redenen": ["gekeurd onder een ouder schema"]}]
    assert lab.uitkomsten(lab.ronde()) == [(DEFINITIONS, "definitie_bijwerken", "uitgevoerd")]
    assert lab.ports.calls == [("definitions", "test")]
    assert lab.acties()[0]["rollback_status"] == "niet_mogelijk"
    assert lab.ronde()["results"][0]["outcome"] == "overgeslagen"   # afkoeling: niet elke cyclus opnieuw
    with pytest.raises(HTTPException):
        lab.ap.rollback(lab.acties()[0]["id"], "beheerder", "kan niet")


def test_onveilige_resultaten_blokkeren_direct_en_nooit_vanzelf_terug(lab: Lab) -> None:
    lab.storing("alfa", uren=2)
    lab.ronde()                                          # afkoeling loopt: veiligheid wacht daar niet op
    lab.ports.rows["alfa"]["unsafe"] = "40 % verdachte resultaten"
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "blokkeren", "uitgevoerd")]
    assert lab.ports.rows["alfa"]["enabled"] is False and lab.store.state("alfa")["status"] == "geblokkeerd"
    lab.ports.rows["alfa"]["unsafe"] = None
    lab.later(days=3)
    assert lab.ronde()["results"] == [] and ("probe", "alfa") not in lab.ports.calls
    assert lab.ports.rows["alfa"]["enabled"] is False


# ------------------------------------------------------------------ experiment met automatische terugdraai
def rangorde(lab: Lab) -> dict[str, int | None]:
    return {s: h["priority"] for s, h in lab.ap.search_hints().items() if s not in (ORDER, DEFINITIONS)}


def test_zoekvolgorde_volgt_de_score_als_experiment(lab: Lab) -> None:
    lab.ports.rows["alfa"]["score"], lab.ports.rows["beta"]["score"] = 0.4, 0.8
    lab.bron("zonder-score")
    assert lab.uitkomsten(lab.ronde()) == [(ORDER, "prioriteit", "uitgevoerd")]
    assert rangorde(lab) == {"alfa": 2, "beta": 1}       # geen score = geen plaats, nooit als 0 geteld
    actie = lab.acties()[0]
    assert actie["evaluate_after"] == lab.nu + timedelta(hours=24) and actie["outcome"] is None
    assert actie["snapshot"] == {"priorities": {"beta": None, "alfa": None}}
    assert actie["evidence"]["baseline"] == {"n": 200, "failures": 4}

    lab.later(hours=3)
    lab.ports.rows["alfa"]["score"] = 0.95               # tijdens een lopend experiment geen tweede wijziging
    assert lab.ronde()["results"] == [] and rangorde(lab) == {"alfa": 2, "beta": 1}


def test_experiment_blijft_staan_als_het_niet_slechter_wordt(lab: Lab) -> None:
    lab.ports.rows["alfa"]["score"], lab.ports.rows["beta"]["score"] = 0.4, 0.8
    lab.ronde()
    lab.later(hours=25)
    assert lab.uitkomsten(lab.ronde()) == [(ORDER, "experiment", "behouden")]
    actie = lab.acties()[0]
    assert actie["outcome"] == "behouden" and actie["status"] == "uitgevoerd"
    assert rangorde(lab) == {"alfa": 2, "beta": 1}


def test_experiment_wordt_automatisch_teruggedraaid_bij_verslechtering(lab: Lab) -> None:
    lab.ports.rows["alfa"]["score"], lab.ports.rows["beta"]["score"] = 0.4, 0.8
    lab.ronde()
    assert rangorde(lab) == {"alfa": 2, "beta": 1}
    lab.later(hours=25)
    for slug in ("alfa", "beta"):                        # slagingsaandeel zakt van 98 % naar 70 %
        lab.ports.rows[slug]["health"] = {"n": 100, "failures": 30, "failing_since": None}
    uit = lab.ronde()
    assert (ORDER, "experiment", "teruggedraaid") in lab.uitkomsten(uit)
    assert rangorde(lab) == {"alfa": None, "beta": None}  # de stand van vóór het experiment
    actie = lab.acties("teruggedraaid")[0]
    assert actie["outcome"] == "teruggedraaid" and actie["rolled_back_by"] == "systeem"
    assert actie["evidence"]["nameting"] == {"n": 200, "failures": 60}
    assert ("systeem", "indexer_autopilot.rolled_back", ORDER) in lab.audit
    assert lab.store.state(ORDER)["manual_override"] is False

    lab.later(hours=30)                                  # dezelfde volgorde wordt niet opnieuw geprobeerd
    assert not any(r["kind"] == "prioriteit" for r in lab.ronde()["results"])
    assert rangorde(lab) == {"alfa": None, "beta": None}


def test_te_weinig_metingen_verlengt_het_experiment(lab: Lab) -> None:
    lab.ports.rows["alfa"]["score"], lab.ports.rows["beta"]["score"] = 0.4, 0.8
    lab.ronde()
    lab.later(hours=25)
    for slug in ("alfa", "beta"):
        lab.ports.rows[slug]["health"] = {"n": 2, "failures": 2, "failing_since": None}
    assert lab.uitkomsten(lab.ronde()) == [(ORDER, "experiment", "verlengd")]
    assert lab.acties()[0]["evaluate_after"] == lab.nu + timedelta(hours=24) and rangorde(lab)["beta"] == 1


def test_slechter_experiment_blijft_staan_tijdens_noodstop_en_draait_daarna_terug(lab: Lab) -> None:
    lab.ports.rows["alfa"]["score"], lab.ports.rows["beta"]["score"] = 0.4, 0.8
    lab.ronde()
    lab.later(hours=25)
    lab.ports.rows["alfa"]["health"] = {"n": 100, "failures": 60, "failing_since": None}
    lab.flags["stopped"] = True
    assert (ORDER, "experiment", "overgeslagen") in lab.uitkomsten(lab.ronde())
    assert rangorde(lab) == {"alfa": 2, "beta": 1}
    lab.flags["stopped"] = False
    assert (ORDER, "experiment", "teruggedraaid") in lab.uitkomsten(lab.ronde())


# ------------------------------------------------------------------ terugdraaien door een beheerder
def test_terugdraaien_herstelt_de_stand_en_geldt_als_handmatige_keuze(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    lab.ronde()
    actie = lab.acties()[0]
    terug = lab.ap.rollback(actie["id"], "beheerder", "deze bron wil ik houden")
    assert terug["status"] == "teruggedraaid" and terug["rollback_status"] == "teruggedraaid"
    assert terug["rolled_back_by"] == "beheerder" and terug["rollback_reason"] == "deze bron wil ik houden"
    assert lab.ports.rows["alfa"]["enabled"] is True
    st = lab.store.state("alfa")
    assert st["status"] == "normaal" and st["manual_override"] is True
    lab.later(hours=30)
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "overgeslagen")]  # niet opnieuw uitzetten
    with pytest.raises(HTTPException) as fout:
        lab.ap.rollback(actie["id"], "beheerder", "nog eens")
    assert fout.value.status_code == 409
    with pytest.raises(HTTPException) as onbekend:
        lab.ap.rollback(999, "beheerder", "bestaat niet")
    assert onbekend.value.status_code == 404


def test_terugdraaien_van_een_activering_zet_de_bron_uit_via_de_ontdekking(lab: Lab) -> None:
    lab.ports.catalog = {"open": kandidaat("open", "K1")}
    lab.ronde()
    lab.ap.rollback(lab.acties()[0]["id"], "beheerder", "toch niet")
    assert lab.ports.calls == [("activate", "open", "test"), ("deactivate", "open", "beheerder")]


def test_mislukte_uitvoering_wordt_vastgelegd_en_niet_elke_cyclus_herhaald(lab: Lab) -> None:
    lab.storing("alfa", uren=30)
    lab.ports.fail_writes = True
    assert lab.uitkomsten(lab.ronde()) == [("alfa", "uitschakelen", "mislukt")]
    actie = lab.acties()[0]
    assert actie["status"] == "mislukt" and actie["error"] == "database onbereikbaar"
    assert lab.store.state("alfa")["status"] == "normaal"
    assert ("test", "indexer_autopilot.failed", "alfa") in lab.audit
    assert lab.ronde()["results"][0]["outcome"] == "overgeslagen"   # afkoeling
    assert len(lab.acties()) == 1


# ------------------------------------------------------------------ status
def test_status_geeft_de_afgesproken_velden(lab: Lab) -> None:
    leeg = lab.ap.status()
    for veld in ("auto_manage_indexers", "auto_manage_free_indexers", "mode", "emergency_stop", "last_cycle_at",
                 "cooldown_active", "pending_inbox_count", "recent_actions_count"):
        assert veld in leeg
    assert leeg["last_cycle_at"] is None and leeg["cooldown_active"] is False and leeg["recent_actions_count"] == 0
    lab.storing("alfa", uren=2)
    lab.ronde()
    vol = lab.ap.status()
    assert vol["last_cycle_at"] == lab.nu and vol["cooldown_active"] is True and vol["recent_actions_count"] == 1
    assert vol["mode"] == "automatisch_veilig" and vol["effective_mode"] == "automatisch_veilig"
    lab.later(hours=30)
    later = lab.ap.status()
    assert later["cooldown_active"] is False and later["recent_actions_count"] == 0
