"""Workflow in 15 stappen, levenscyclus, inbox en de routes onder /api/v1/discovery (architectuur §5.3–5.6,
dreigingsmodel §4.15, 4.18, 4.19). Controles van bronnen lopen via een nep-probe: er gaat niets het netwerk op."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from fastapi import HTTPException

from mso import jobs, state
from mso import settings_registry as sr
from mso.domain import outcomes
from mso.features.discovery import api, bundled, catalog, inbox, workflow
from mso.features.indexers import registry
from mso.vault import get_vault

PROV = {"source": "eigen/voorbeeld", "version": "1", "retrieved": "2026-12-01", "license": "MIT",
        "sha256": "a" * 64, "modified": False}
BASE = "/api/v1/discovery"


@pytest.fixture(autouse=True)
def alleen_voorbeelden(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deze proeven gaan over de voorbeeldcatalogus en tellen haar regels; de echte open torrentbronnen uit
    ``bundled.OPEN_TORRENTS`` hebben hun eigen proef (``test_torrent_without_prowlarr.py``)."""
    monkeypatch.setattr(catalog, "BUNDLED", {**catalog.BUNDLED, "entries": bundled.EXAMPLES})


def regel(cid: str = "open-nzb", **kw: Any) -> dict[str, Any]:
    return {"id": cid, "label": cid, "adapter": "newznab", "protocol": "usenet", "url": f"https://{cid}.example.org",
            "categories": ["tv", "movies"], "scopes": ["normal"], "access": {"kind": "open"}, "provenance": PROV, **kw}


def laad(*regels: dict[str, Any], trust: str = "kanaal") -> None:
    doc = catalog.CatalogFile.model_validate({"catalog": "proef", "version": "1", "entries": list(regels)})
    catalog.store(doc, trust=trust, actor="test")


def goed(e: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "status": "healthy", "message": "ok"}


def stuk(e: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False, "status": "offline", "error_status": "timeout", "message": "geen antwoord"}


def ronde(probe: Any = goed, **hooks: Any) -> dict[str, Any]:
    return workflow.run("test", workflow.Hooks(probe=probe, **hooks))


def stand(cid: str = "open-nzb") -> dict[str, Any]:
    e = catalog.entry(cid)
    assert e is not None
    return e


def aan(cid: str = "open-nzb") -> bool | None:
    row = registry.get_row(cid)
    return None if row is None else bool(row["enabled"])


def overgangen(db: Any, cid: str = "open-nzb") -> list[tuple[str, str]]:
    rows = db.fetchall("SELECT detail FROM audit_log WHERE action='discovery.lifecycle' AND target=%s ORDER BY id",
                       (cid,))
    return [(r["detail"]["van"], r["detail"]["naar"]) for r in rows]


@pytest.fixture()
def sab(db: Any) -> None:
    db.execute("UPDATE connectors SET enabled=true, url=%s WHERE id='sabnzbd'", ("http://localhost",))


def naar_actief(db: Any, *regels: dict[str, Any]) -> None:
    laad(*(regels or (regel(),)))
    ronde()
    db.execute("UPDATE discovery_state SET trial_until = now() - interval '1 day', ok_probes = 5 "
               "WHERE lifecycle = 'proef'")
    ronde()


# ------------------------------------------------------------------ het automatische pad voor gratis bronnen
def test_meegeleverde_voorbeelden_worden_getoond_maar_nooit_beproefd(db: Any, sab: None, manage_mode: None) -> None:
    """Verse installatie: de catalogus is niet leeg, maar een voorbeeldadres krijgt geen proef, vraag of verzoek."""
    gevraagd: list[str] = []
    uit = ronde(probe=lambda e: gevraagd.append(e["id"]) or goed(e))
    assert uit["steps"]["1_geladen"] == uit["entries"] == len(catalog.BUNDLED["entries"]) > 0
    assert uit["steps"]["5_voorbeeld"] == uit["entries"] and not gevraagd
    assert {e["lifecycle"] for e in catalog.entries()} == {"ontdekt"}
    assert all(e["reason"].startswith("voorbeeldregel") for e in catalog.entries())
    assert not registry.list_rows() and inbox.waiting()["count"] == 0


def test_voorbeeldregels_tellen_niet_mee_in_de_live_tellingen(viewer: Any, db: Any, sab: None,
                                                              manage_mode: None) -> None:
    """Audit N5, N11: de meegeleverde voorbeelden (``access.example``) staan apart; de totalen tellen alleen
    echte catalogusregels."""
    ronde()                                                    # laadt de meegeleverde voorbeelden
    voorbeelden = len(catalog.BUNDLED["entries"])
    status = viewer.get(BASE + "/status").json()
    assert status["by_class"] == {} and status["by_lifecycle"] == {} and status["examples"] == voorbeelden > 0
    assert viewer.get(BASE + "/costs").json()["indexers"]["catalog_by_cost"] == {}
    laad(regel(), regel("betaald", access={"kind": "paid"}))  # twee echte regels erbij
    ronde()
    status = viewer.get(BASE + "/status").json()
    assert status["by_class"] == {"K1": 1, "K4": 1} and status["examples"] == voorbeelden
    assert status["by_lifecycle"].get("proef") == 1 and sum(status["by_lifecycle"].values()) <= 2
    assert viewer.get(BASE + "/costs").json()["indexers"]["catalog_by_cost"] == {"gratis": 1, "betaald": 1}
    assert viewer.get(BASE + "/catalog").json()["count"] == voorbeelden + 2  # de lijst toont ze wel, als voorbeeld


def test_open_bron_wordt_zelf_beproefd_en_geactiveerd(db: Any, sab: None, manage_mode: None) -> None:
    laad(regel())
    uit = ronde()
    assert uit["steps"]["9_proef"] == 1 and uit["steps"]["10_gecontroleerd"] == 1
    e = stand()
    assert e["lifecycle"] == "proef" and e["direct_slug"] == "open-nzb" and e["trial_until"] is not None
    assert aan() is False  # proef = uit voor productiezoekvragen
    ronde()
    assert stand()["lifecycle"] == "proef"  # de proefperiode loopt nog

    db.execute("UPDATE discovery_state SET trial_until = now() - interval '1 hour'")
    assert ronde()["steps"]["13_actief"] == 1
    assert stand()["lifecycle"] == "actief" and aan() is True
    assert overgangen(db) == [("ontdekt", "proef"), ("proef", "actief")]  # elke overgang een auditregel
    assert inbox.waiting()["count"] == 0  # K1 kost de eigenaar geen handeling
    assert db.scalar("SELECT count(*) FROM discovery_runs WHERE finished_at IS NOT NULL") == 3


@pytest.mark.parametrize("rem", ["alleen_lezen", "pauze", "noodrem"])
def test_zonder_automatisering_wordt_niets_aangemaakt_of_geactiveerd(db: Any, sab: None, rem: str) -> None:
    if rem != "alleen_lezen":
        state.set_state("mode", "manage")
        state.set_state("paused" if rem == "pauze" else state.HOLD_KEY, True if rem == "pauze" else {"active": True})
    laad(regel())
    uit = ronde()
    assert uit["automation"] is False
    e = stand()
    assert e["lifecycle"] == "ontdekt" and e["reason"].startswith("wacht op beheermodus")
    assert aan() is None and overgangen(db) == []


def test_bestaande_actieve_bron_wordt_bij_noodrem_niet_uitgezet(db: Any, sab: None, manage_mode: None) -> None:
    outcomes.upsert_source("prowlarr:1", "nzb_indexer", "Andere bron", "prowlarr")
    naar_actief(db)
    sr.put({"discovery.failures_before_disable": 1}, "test")
    state.set_state(state.HOLD_KEY, {"active": True})
    ronde(stuk)
    e = stand()
    assert e["lifecycle"] == "actief" and aan() is True and e["consecutive_failures"] == 1  # controles lopen door


def test_ongeschikt_zonder_downloader(db: Any, manage_mode: None) -> None:
    laad(regel(), regel("torrents", adapter="torznab", protocol="torrent"), regel("leeg", categories=[]))
    uit = ronde()
    assert uit["steps"]["5_ongeschikt"] == 3 and "geen downloader" in stand()["reason"]
    assert aan() is None and aan("torrents") is None


# ------------------------------------------------------------------ dubbelingen
def test_dubbelingen_worden_niet_opnieuw_toegevoegd(db: Any, sab: None, manage_mode: None) -> None:
    registry.save({"kind": "newznab", "label": "Bestaand", "url": "https://www.dubbel.example.org", "enabled": True},
                  slug="bestaand")
    outcomes.upsert_source("prowlarr:7", "nzb_indexer", "Naam Dubbel", "prowlarr")
    laad(regel("host-dubbel", url="https://dubbel.example.org/"),
         regel("naam-dubbel"),
         regel("eerste", url="https://zelfde.example.org"),
         regel("tweede", url="https://api.zelfde.example.org"),
         regel("bestaand", url="https://anders.example.org"))
    uit = ronde()
    assert uit["steps"]["6_dubbel"] == 4
    assert stand("host-dubbel")["duplicate_of"] == "direct:bestaand"
    assert stand("naam-dubbel")["duplicate_of"] == "prowlarr:7"
    assert stand("tweede")["duplicate_of"] == "catalogus:eerste"
    assert stand("bestaand")["duplicate_of"] == "direct:bestaand"  # zelfde naam als een eigen indexer
    assert stand("eerste")["lifecycle"] == "proef"
    assert registry.get_row("bestaand")["url"] == "https://www.dubbel.example.org"  # type: ignore[index]
    with pytest.raises(HTTPException) as fout:  # de sleutel van de eigen indexer wordt nooit overschreven
        workflow.set_secret("bestaand", "nieuwe-sleutel", "admin")
    assert fout.value.status_code == 409


# ------------------------------------------------------------------ account, sleutel, betaling, voorwaarden
def test_account_en_voorwaarden_gaan_naar_de_inbox(db: Any, sab: None, manage_mode: None) -> None:
    laad(regel("met-account", access={"kind": "free_limited", "api_key": True, "daily_quota": 100,
                                      "terms_acceptance": True}))
    ronde()
    ronde()  # idempotent: één beslissing is één regel
    e = stand("met-account")
    assert e["access_class"] == "K3" and e["lifecycle"] == "wacht_op_jou" and aan("met-account") is None
    wacht = inbox.waiting()
    assert wacht["count"] == 2 and len(wacht["groups"]) == 1  # gebundeld per indexer
    soorten = {i["kind"]: i for i in wacht["groups"][0]["items"]}
    assert set(soorten) == {"account_nodig", "voorwaarden"}
    assert "Maak zelf een account aan" in soorten["account_nodig"]["ask"]
    assert all(i["why"] and i["yields"] and i["if_ignored"] for i in soorten.values())

    geheim = "sleutel-van-de-eigenaar-123"
    workflow.set_secret("met-account", geheim, "admin")
    assert get_vault().get("indexer.met-account.api_key") == geheim
    for tabel in ("audit_log", "discovery_state", "discovery_inbox", "indexer_catalog", "settings"):
        assert not db.scalar(f"SELECT count(*) FROM {tabel} t WHERE to_jsonb(t)::text LIKE %s", (f"%{geheim}%",))
    ronde()
    assert stand("met-account")["lifecycle"] == "wacht_op_jou"  # voorwaarden aanvaardt alleen de eigenaar zelf
    workflow.choose("met-account", "admin")
    ronde()
    e = stand("met-account")
    assert e["lifecycle"] == "proef" and inbox.waiting()["count"] == 0
    assert registry.get_row("met-account")["daily_quota"] == 100  # type: ignore[index]


def test_voorkeur_bepaalt_wat_er_wordt_voorgesteld(db: Any, sab: None, manage_mode: None) -> None:
    def gat(e: dict[str, Any]) -> str:
        return "12 gemiste items in 90 dagen (tussen 8 en 17)"

    laad(regel(), regel("betaald", access={"kind": "paid", "api_key": True}),
         regel("uitnodiging", access={"kind": "invite"}), regel("prive", access={"kind": "private"},
                                                                 adapter="torznab", protocol="torrent"))
    db.execute("UPDATE connectors SET enabled=true, url=%s WHERE id='qbittorrent'", ("http://localhost",))
    sr.put({"indexers.onboarding_preference": "zelf_kiezen"}, "test")
    ronde(gap=gat)
    assert stand()["lifecycle"] == "wacht_op_jou" and aan() is None  # niets zonder keuze
    assert [g["catalog_id"] for g in inbox.waiting()["groups"]] == ["open-nzb"]
    assert stand("betaald")["lifecycle"] == "ontdekt"

    sr.put({"indexers.onboarding_preference": "gratis_zelf"}, "test")
    ronde(gap=gat)
    assert stand()["lifecycle"] == "proef" and inbox.waiting()["count"] == 0  # betaald wordt niet voorgesteld

    sr.put({"indexers.onboarding_preference": "gratis_eerst_advies"}, "test")
    ronde()  # geen meting → geen uitspraak
    assert inbox.waiting()["count"] == 0
    ronde(gap=gat)
    [groep] = inbox.waiting()["groups"]
    assert groep["catalog_id"] == "betaald" and groep["items"][0]["kind"] == "betaling_overwegen"
    assert "12 gemiste items" in groep["items"][0]["why"] and "nooit" in groep["items"][0]["ask"]
    assert aan("betaald") is None  # alleen advies
    for cid in ("uitnodiging", "prive"):  # K5 en K6: alleen tonen
        assert stand(cid)["lifecycle"] == "ontdekt" and aan(cid) is None
    with pytest.raises(HTTPException):
        workflow.choose("uitnodiging", "admin")


# ------------------------------------------------------------------ defect, herstel, quarantaine
def test_defecte_bron_gaat_tijdelijk_uit_en_komt_terug_na_herstel(db: Any, sab: None, manage_mode: None) -> None:
    naar_actief(db)
    sr.put({"discovery.failures_before_disable": 2}, "test")
    ronde(stuk)
    assert stand()["lifecycle"] == "actief"  # nog onder de drempel
    uit = ronde(stuk)
    assert uit["steps"]["14_laatste_bron_blijft_aan"] == 1  # nooit de laatste werkende bron van een protocol
    assert stand()["lifecycle"] == "actief" and aan() is True

    outcomes.upsert_source("prowlarr:1", "nzb_indexer", "Andere bron", "prowlarr")
    assert ronde(stuk)["steps"]["14_tijdelijk_uit"] == 1
    e = stand()
    assert e["lifecycle"] == "proef" and e["reason"].startswith("verval") and aan() is False
    ronde(stuk)
    assert stand()["lifecycle"] == "proef" and aan() is False  # blijft uit zolang de bron faalt
    assert ronde(goed)["steps"]["13_actief"] == 1  # één goed antwoord volstaat
    e = stand()
    assert e["lifecycle"] == "actief" and e["reason"] == "hersteld" and aan() is True
    assert overgangen(db)[-2:] == [("actief", "proef"), ("proef", "actief")]
    rij = registry.get_row("open-nzb")
    assert rij is not None
    # de klasse van de catalogusregel staat op de rij (audit N5, B2): een open bron wordt nooit stilzwijgend K7
    assert rij["access_class"] == e["access_class"] and e["access_class"] in ("K1", "K2")


def test_proef_afgewezen_wordt_uitgezet_maar_nooit_verwijderd(db: Any, sab: None, manage_mode: None) -> None:
    sr.put({"discovery.failures_before_disable": 2}, "test")
    laad(regel())
    ronde(stuk)
    db.execute("UPDATE discovery_state SET trial_until = now() - interval '1 hour'")
    assert ronde(stuk)["steps"]["15_uit"] == 1
    e = stand()
    assert e["lifecycle"] == "uit" and e["reason"].startswith("proef afgewezen")
    assert aan() is False and stand()["present"] is True
    ronde(goed)
    assert stand()["lifecycle"] == "uit"  # geen eindeloze herhaling


def test_challenge_stopt_en_wordt_gemeld(db: Any, sab: None, manage_mode: None) -> None:
    aanroepen: list[str] = []

    def challenge(e: dict[str, Any]) -> dict[str, Any]:
        aanroepen.append(e["id"])
        return {"ok": False, "status": "challenge_required", "message": "captcha gevraagd"}

    outcomes.upsert_source("prowlarr:1", "nzb_indexer", "Andere bron", "prowlarr")
    naar_actief(db)
    ronde(challenge)
    assert stand()["lifecycle"] == "quarantaine" and aan() is False
    assert inbox.waiting()["groups"][0]["items"][0]["kind"] == "challenge_gevraagd"
    ronde(challenge)
    assert aanroepen == ["open-nzb"]  # in quarantaine wordt de bron niet meer bevraagd
    workflow.reactivate("open-nzb", "admin")  # uit quarantaine: alleen door een beheerder
    assert stand()["lifecycle"] == "proef" and aan() is False and inbox.waiting()["count"] == 0


def test_geweigerde_sleutel_wacht_op_de_eigenaar(db: Any, sab: None, manage_mode: None) -> None:
    def geweigerd(e: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False, "status": "auth_failed", "error_status": "auth_error",
                "message": "verzoek https://x.example.org/api?apikey=abcdef0123456789 geweigerd"}

    laad(regel("met-account", access={"kind": "free_account", "api_key": True}))
    workflow.set_secret("met-account", "oude-sleutel", "admin")
    ronde()
    assert stand("met-account")["lifecycle"] == "proef"
    ronde(geweigerd)
    e = stand("met-account")
    assert e["lifecycle"] == "wacht_op_jou" and "abcdef0123456789" not in (e["last_error"] or "")
    assert inbox.waiting()["groups"][0]["items"][0]["kind"] == "sleutel_verlopen"
    ronde()
    assert stand("met-account")["lifecycle"] == "wacht_op_jou"  # niet opnieuw proberen met dezelfde sleutel
    workflow.set_secret("met-account", "nieuwe-sleutel", "admin")
    ronde()
    assert stand("met-account")["lifecycle"] == "proef" and inbox.waiting()["count"] == 0


def test_door_de_eigenaar_uitgezet_blijft_uit(db: Any, sab: None, manage_mode: None) -> None:
    naar_actief(db)
    workflow.disable("open-nzb", "admin", "wil ik niet")
    e = stand()
    assert e["lifecycle"] == "uit" and e["owner_disabled"] is True and aan() is False
    ronde(goed)
    ronde(goed)
    assert stand()["lifecycle"] == "uit" and aan() is False
    assert overgangen(db)[-1] == ("actief", "uit")


# ------------------------------------------------------------------ K8: nooit te activeren
def test_uitzetten_en_terugzetten_vragen_beheermodus_en_geen_noodrem(admin: Any, db: Any, sab: None,
                                                                   manage_mode: None) -> None:
    """Audit N5, N10: ``disable`` en ``reactivate`` wijzigen een indexer en volgen dus dezelfde grenzen als
    ``activate``: alleen in beheermodus en niet tijdens de noodrem. Een geweigerde handeling wijzigt niets."""
    naar_actief(db)
    voor = (stand()["lifecycle"], aan())
    for zet, herstel in ((lambda: state.set_state("mode", "read_only"), lambda: state.set_state("mode", "manage")),
                         (lambda: state.set_state(state.HOLD_KEY, {"active": True}),
                          lambda: state.set_state(state.HOLD_KEY, {"active": False}))):
        zet()
        with pytest.raises(HTTPException) as fout:
            workflow.disable("open-nzb", "admin", "proef")
        assert fout.value.status_code == 409
        antwoord = admin.post(BASE + "/entries/open-nzb/disable", json={"reason": "proef"})
        assert antwoord.status_code == 409 and (stand()["lifecycle"], aan()) == voor
        herstel()
    workflow.disable("open-nzb", "admin", "proef")            # in beheermodus zonder noodrem lukt het
    assert stand()["lifecycle"] == "uit" and aan() is False
    for zet, herstel in ((lambda: state.set_state("mode", "read_only"), lambda: state.set_state("mode", "manage")),
                         (lambda: state.set_state(state.HOLD_KEY, {"active": True}),
                          lambda: state.set_state(state.HOLD_KEY, {"active": False}))):
        zet()
        with pytest.raises(HTTPException) as fout:
            workflow.reactivate("open-nzb", "admin")
        assert fout.value.status_code == 409 and stand()["lifecycle"] == "uit"
        assert admin.post(BASE + "/entries/open-nzb/reactivate").status_code == 409
        herstel()
    workflow.reactivate("open-nzb", "admin")
    assert stand()["lifecycle"] == "proef"


def test_geblokkeerde_bron_is_nooit_te_activeren(db: Any, sab: None, manage_mode: None) -> None:
    laad(regel("captcha", access={"kind": "open", "challenge": True}))
    assert ronde()["steps"]["4_geblokkeerd"] == 1
    assert stand("captcha")["lifecycle"] == "ontdekt" and aan("captcha") is None
    for handeling in (lambda: workflow.activate("captcha", "admin"), lambda: workflow.choose("captcha", "admin"),
                      lambda: workflow.set_secret("captcha", "x", "admin"),
                      lambda: workflow.reactivate("captcha", "admin")):
        with pytest.raises(HTTPException) as fout:
            handeling()
        assert fout.value.status_code == 409 and "K8" in fout.value.detail
    assert not get_vault().has("indexer.captcha.api_key")


def test_herclassificatie_naar_k8_zet_een_actieve_bron_in_quarantaine(db: Any, sab: None, manage_mode: None) -> None:
    naar_actief(db)
    laad(regel(provenance={**PROV, "license": "GPL-2.0-only"}))  # nieuwe catalogusversie
    assert stand()["access_class"] == "K8"
    ronde()
    assert stand()["lifecycle"] == "quarantaine" and aan() is False
    assert inbox.waiting()["groups"][0]["items"][0]["kind"] == "quarantaine_beoordelen"
    with pytest.raises(HTTPException):
        workflow.reactivate("open-nzb", "admin")


def test_handmatig_activeren_vraagt_beheermodus_en_sleutel(db: Any, sab: None, manage_mode: None) -> None:
    laad(regel(), regel("met-account", access={"kind": "free_account", "api_key": True}),
         regel("prive", access={"kind": "private"}))
    ronde()
    with pytest.raises(HTTPException, match="proef"):
        workflow.activate("met-account", "admin")  # nog niet beproefd
    with pytest.raises(HTTPException):
        workflow.activate("prive", "admin")  # K6: verplichtingen zijn nog geen vergrendelde grens
    state.set_state("mode", "read_only")
    with pytest.raises(HTTPException) as fout:
        workflow.activate("open-nzb", "admin")
    assert fout.value.status_code == 409 and aan() is False  # in alleen-lezen geen activering
    state.set_state("mode", "manage")
    workflow.activate("open-nzb", "admin")
    assert stand()["lifecycle"] == "actief" and aan() is True


# ------------------------------------------------------------------ routes: rollen, beleid, kosten, planner
def test_routes_volgen_de_rollen(client: Any, viewer: Any, operator: Any, admin: Any, db: Any) -> None:
    lezen = ("/classes", "/catalog", "/status", "/runs", "/inbox", "/costs")
    for pad in lezen:
        assert client.get(BASE + pad).status_code == 401, pad
        assert viewer.get(BASE + pad).status_code == 200, pad
    inhoud = json.dumps({"catalog": "eigen", "version": "1", "entries": [regel()]})
    body = {"content": inhoud, "sha256": hashlib.sha256(inhoud.encode()).hexdigest()}
    schrijven = [("/catalog/import", body), ("/entries/open-nzb/choose", None),
                 ("/entries/open-nzb/secret", {"value": "sleutel"}), ("/entries/open-nzb/activate", None),
                 ("/entries/open-nzb/disable", {"reason": "proef"}), ("/entries/open-nzb/reactivate", None)]
    for pad, data in schrijven:
        assert client.post(BASE + pad, json=data).status_code in (401, 403), pad
        assert viewer.post(BASE + pad, json=data).status_code == 403, pad
        assert operator.post(BASE + pad, json=data).status_code == 403, pad
    assert viewer.post(BASE + "/run").status_code == 403
    assert db.scalar("SELECT count(*) FROM indexer_catalog") == 0

    assert len(viewer.get(BASE + "/classes").json()["items"]) == 8
    assert viewer.get(BASE + "/status").json()["preference"] == "gratis_zelf"
    fout = admin.post(BASE + "/catalog/import", json={**body, "sha256": "0" * 64})
    assert fout.status_code == 422 and db.scalar("SELECT count(*) FROM indexer_catalog") == 0
    goed_antwoord = admin.post(BASE + "/catalog/import", json=body)
    assert goed_antwoord.status_code == 200 and goed_antwoord.json()["classes"] == {"K1": 1}
    [item] = viewer.get(BASE + "/catalog", params={"access_class": "K1"}).json()["items"]
    assert item["provenance"]["license"] == "MIT" and item["class_name"] == "Open" and item["trust"] == "beheerder"
    assert item["indexer_cost"] == "gratis"
    assert viewer.get(BASE + "/catalog", params={"access_class": "K9"}).status_code == 422


def test_k8_en_sleutel_via_de_api(admin: Any, viewer: Any, db: Any, manage_mode: None) -> None:
    laad(regel("captcha", access={"kind": "open", "automation_forbidden": True}),
         regel("met-account", access={"kind": "free_account", "api_key": True}))
    for pad, data in (("activate", None), ("choose", None), ("secret", {"value": "x"}), ("reactivate", None)):
        antwoord = admin.post(f"{BASE}/entries/captcha/{pad}", json=data)
        assert antwoord.status_code == 409 and "K8" in antwoord.text, pad
    assert admin.post(BASE + "/entries/bestaat-niet/activate").status_code == 404

    geheim = "plak-sleutel-456"
    antwoord = admin.post(BASE + "/entries/met-account/secret", json={"value": geheim})
    assert antwoord.status_code == 200 and geheim not in antwoord.text
    assert geheim not in viewer.get(BASE + "/catalog").text
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='discovery.secret_set'") == 1
    assert not db.scalar("SELECT count(*) FROM audit_log a WHERE to_jsonb(a)::text LIKE %s", (f"%{geheim}%",))


def test_indexerkosten_en_providerkosten_staan_apart(viewer: Any, db: Any) -> None:
    outcomes.upsert_source("prowlarr:1", "nzb_indexer", "Betaalde indexer", "prowlarr")
    outcomes.upsert_source("provider:voorbeeld", "usenet_provider", "Voorbeeldprovider", "mso")
    db.execute("INSERT INTO services(source_id, kind, label, billing, amount_cents) VALUES "
               "('prowlarr:1','nzb_indexer','Betaalde indexer','yearly',1200),"
               "('provider:voorbeeld','usenet_provider','Voorbeeldprovider','monthly',400)")
    laad(regel(), regel("betaald", access={"kind": "paid"}))
    body = viewer.get(BASE + "/costs").json()
    assert set(body) == {"indexers", "usenet_providers"}  # geen gezamenlijk totaal
    assert [i["id"] for i in body["indexers"]["items"]] == ["prowlarr:1"]
    assert [i["id"] for i in body["usenet_providers"]["items"]] == ["provider:voorbeeld"]
    assert body["indexers"]["items"][0]["amount_cents"] == 1200
    assert body["indexers"]["catalog_by_cost"] == {"gratis": 1, "betaald": 1}


def test_ronde_via_de_api_en_dagelijkse_planner(operator: Any, db: Any, worker: Any) -> None:
    [schema] = [s for s in jobs.SCHEDULES if s.kind == api.JOB]
    assert schema.every_s == 3600 and sr.REGISTRY["discovery.interval_h"].default == 24  # standaard dagelijks
    assert api._due() is True
    antwoord = operator.post(BASE + "/run")
    assert antwoord.status_code == 200
    assert operator.post(BASE + "/run").json()["job_id"] == antwoord.json()["job_id"]  # geen dubbele ronde
    worker.drain()
    assert db.scalar("SELECT count(*) FROM discovery_runs WHERE finished_at IS NOT NULL") == 1
    assert api._due() is False  # binnen het interval geen nieuwe ronde
    db.execute("UPDATE discovery_runs SET started_at = now() - interval '25 hours'")
    assert api._due() is True
    sr.put({"discovery.enabled": False}, "test")
    assert api._due() is False
