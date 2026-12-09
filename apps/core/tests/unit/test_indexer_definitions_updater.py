"""Indexer Definition Update Manager (architectuur §9, dreigingsmodel §4.10): integriteit van een ronde, herkomst
en licentie, gewijzigde velden, quarantaine, gefaseerde uitrol, automatische terugval, wijzigingslog per definitie
en verouderde adapters. Zonder database: opslag in het geheugen, een nep-klok en een nep-audit."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mso.features.indexer_definitions import updater as U
from mso.features.indexer_engine.errors import EngineError

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie" / "yaml"
GELDIG = (VECTOREN / "def_geldig.yaml").read_text(encoding="utf-8")
HERKOMST = {"source": "eigen/testlab", "version": "1", "retrieved": "2026-12-01", "license": "GPL-3.0-or-later",
            "modified": False}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inhoud(def_id: str = "mso-testlab-html", extra: str = "", **vervang: str) -> bytes:
    tekst = GELDIG.replace("id: mso-testlab-html", f"id: {def_id}") + extra
    for oud, nieuw in vervang.items():
        assert oud in tekst
        tekst = tekst.replace(oud, nieuw)
    return tekst.encode()


class Lab:
    """Eén manager met geheugenopslag, verzetbare klok, auditlijst en schakelaar voor de automatisering."""

    def __init__(self) -> None:
        self.nu = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
        self.audit: list[tuple[str, str, str]] = []
        self.aan = True
        self.store = U.MemoryStore()
        self.m = U.UpdateManager(self.store, audit=lambda actor, action, summary, target, detail: self.audit.append(
            (action, target, summary)), allowed=lambda: self.aan, clock=lambda: self.nu)
        self.serial = 0

    def later(self, uren: float) -> None:
        self.nu += timedelta(hours=uren)

    def overzicht(self, bestanden: dict[str, tuple[int, bytes]], register: str = "eigen", **per_id: dict[str, Any]
                  ) -> tuple[bytes, dict[str, bytes]]:
        self.serial += 1
        regels = [{"id": i, "version": v, "sha256": sha(b), "provenance": HERKOMST,
                   **per_id.get(i.replace("-", "_"), {})} for i, (v, b) in bestanden.items()]
        doc = json.dumps({"register": register, "serial": self.serial, "definitions": regels}).encode()
        return doc, {i: b for i, (_, b) in bestanden.items()}

    def ronde(self, bestanden: dict[str, tuple[int, bytes]], register: str = "eigen", **per_id: dict[str, Any]
              ) -> dict[str, Any]:
        doc, files = self.overzicht(bestanden, register, **per_id)
        return self.m.run_round(register, doc, sha(doc), lambda e: files[e.id])

    def stand(self, def_id: str = "mso-testlab-html") -> dict[int, str]:
        return {v["version"]: v["state"] for v in self.store.get(def_id)["versions"]}

    def actief(self, def_id: str = "mso-testlab-html") -> Lab:
        """Breng de jongste staged-versie via de kanarie naar actief. De kanarie krijgt eerst genoeg gezonde
        metingen: zonder metingen promoveert zij nooit vanzelf (audit N5, N3)."""
        self.m.advance()
        for record in self.store.all():
            for v in record["versions"]:
                if v["state"] == "canary":
                    self.m.observe(record["id"], v["version"], ok=U.MIN_SAMPLES, found=U.MIN_SAMPLES)
        self.later(U.CANARY_HOURS + 1)
        self.m.advance()
        return self


# ------------------------------------------------------------------ gefaseerde uitrol
def test_nieuwe_definitie_loopt_staged_canary_actief_met_log_en_audit() -> None:
    lab = Lab()
    rapport = lab.ronde({"mso-testlab-html": (1, inhoud())})
    assert rapport["staged"] == ["mso-testlab-html"] and lab.stand() == {1: "staged"}
    assert lab.m.definition_for("mso-testlab-html") is None           # staged wordt nog door niemand gebruikt
    assert lab.m.advance() == [{"id": "mso-testlab-html", "version": 1, "state": "canary"}]
    assert lab.m.definition_for("mso-testlab-html") is None
    assert lab.m.definition_for("mso-testlab-html", canary=True).version == 1   # alleen Diagnose en het kanariedeel
    lab.later(U.CANARY_HOURS - 1)
    assert lab.m.advance() == []                                      # de kanariefase duurt standaard 24 uur
    lab.later(2)
    assert lab.m.advance() == [] and lab.stand() == {1: "canary"}     # tijd alleen is geen bewijs: geen metingen
    lab.m.observe("mso-testlab-html", 1, ok=U.MIN_SAMPLES, found=U.MIN_SAMPLES)
    assert lab.m.advance() == [{"id": "mso-testlab-html", "version": 1, "state": "actief"}]
    defn = lab.m.definition_for("mso-testlab-html")
    assert defn.version == 1 and defn.label == f"1:{sha(inhoud())[:12]}"
    log = lab.store.get("mso-testlab-html")["changelog"]
    assert [r["event"] for r in log] == ["actief", "canary", "staged"]
    assert [a for a, _, _ in lab.audit] == ["definition.staged", "definition.round", "definition.canary",
                                            "definition.actief"]
    beeld = lab.m.overview()[0]
    assert "content" not in beeld["versions"][0] and beeld["versions"][0]["provenance"]["license"] == "GPL-3.0-or-later"
    assert beeld["versions"][0]["provenance"]["sha256"] == sha(inhoud())


def test_kanarie_zonder_voldoende_metingen_wordt_nooit_vanzelf_actief() -> None:
    """Audit N5, N3: onder ``MIN_SAMPLES`` waarnemingen blijft de kanarie kanarie, hoe lang het ook duurt; pas met
    genoeg metingen (of door een beheerder) wordt zij actief."""
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.m.advance()
    lab.m.observe("mso-testlab-html", 1, ok=U.MIN_SAMPLES - 1, found=U.MIN_SAMPLES - 1)
    for _ in range(5):
        lab.later(U.CANARY_HOURS * 10)
        assert lab.m.advance() == [] and lab.stand() == {1: "canary"}
    assert lab.m.definition_for("mso-testlab-html") is None           # en dus door geen gewone zoekvraag gebruikt
    lab.m.observe("mso-testlab-html", 1, ok=1, found=1)               # de twintigste meting
    assert lab.m.advance() == [{"id": "mso-testlab-html", "version": 1, "state": "actief"}]
    hand = Lab()                                                      # zonder metingen kan alleen een beheerder
    hand.ronde({"mso-testlab-html": (1, inhoud())})
    hand.m.advance()
    assert hand.m.promote("mso-testlab-html", 1, "beheerder")["state"] == "actief"


def test_automatisering_uit_dan_blijft_alles_staan_maar_een_beheerder_kan_een_stap_zetten() -> None:
    lab = Lab()
    lab.aan = False
    lab.ronde({"mso-testlab-html": (1, inhoud())})      # ophalen en valideren mag in elke modus
    assert lab.m.advance() == [] and lab.stand() == {1: "staged"}
    assert lab.m.promote("mso-testlab-html", 1, "beheerder")["state"] == "canary"
    assert lab.m.promote("mso-testlab-html", 1, "beheerder")["state"] == "actief"
    with pytest.raises(LookupError):
        lab.m.promote("mso-testlab-html", 1, "beheerder")
    with pytest.raises(LookupError):
        lab.m.promote("bestaat-niet", 1, "beheerder")


def test_bijwerken_houdt_de_vorige_versies_en_meldt_de_gewijzigde_velden() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    for versie in (2, 3, 4):
        nieuw = inhoud(**{"selector: td.size": f"selector: td.size{versie}"})
        assert lab.ronde({"mso-testlab-html": (versie, nieuw)})["staged"] == ["mso-testlab-html"]
        assert lab.m.definition_for("mso-testlab-html").version == versie - 1   # de oude blijft werken tot activeren
        lab.actief()
    assert lab.stand() == {4: "actief", 3: "vorige", 2: "vorige"}               # minstens twee terug bewaard
    versie4 = lab.m.overview()[0]["versions"][0]
    assert versie4["changes"] == ["search.fields.size.selector"]
    assert lab.store.get("mso-testlab-html")["changelog"][0]["changes"] == ["search.fields.size.selector"]
    assert U.changed_fields({"a": [1, {"b": 2}], "c": 1}, {"a": [1, {"b": 3}], "d": 1}) == ["a.1.b", "c", "d"]


# ------------------------------------------------------------------ integriteit: de hele ronde of niets
def test_afwijkend_overzicht_bestand_of_versie_weigert_de_hele_ronde() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (2, inhoud()), "tweede": (1, inhoud("tweede"))})
    lab.actief()
    voor = json.dumps(lab.store.records, sort_keys=True)
    goed = inhoud(**{"selector: td.size": "selector: td.grootte"})

    def geweigerd(reden: str, doc: bytes, verwacht: str, files: dict[str, bytes]) -> None:
        with pytest.raises(U.RoundRejected) as fout:
            lab.m.run_round("eigen", doc, verwacht, lambda e: files[e.id])
        assert fout.value.reason == reden
        assert json.dumps(lab.store.records, sort_keys=True) == voor      # niets gewijzigd, vorige versie blijft actief
        assert lab.m.definition_for("mso-testlab-html").version == 2

    doc, files = lab.overzicht({"mso-testlab-html": (3, goed), "tweede": (1, inhoud("tweede"))})
    geweigerd("overzicht", doc + b" ", sha(doc), files)                                   # gewijzigd overzicht
    geweigerd("overzicht", doc, "0" * 64, files)
    geweigerd("bestand", doc, sha(doc), {**files, "mso-testlab-html": goed + b"# x"})     # gewijzigd bestand
    geweigerd("bestand", doc, sha(doc), {"tweede": files["tweede"]})                      # bestand niet op te halen
    doc, files = lab.overzicht({"mso-testlab-html": (3, goed)})
    geweigerd("ontbrekende_regel", doc, sha(doc), files)                                  # ontbrekende regel
    doc, files = lab.overzicht({"mso-testlab-html": (1, goed), "tweede": (1, inhoud("tweede"))})
    geweigerd("teruggezet", doc, sha(doc), files)                                         # oudere versie
    doc, files = lab.overzicht({"mso-testlab-html": (2, goed), "tweede": (1, inhoud("tweede"))})
    geweigerd("teruggezet", doc, sha(doc), files)                                         # zelfde versie, andere inhoud
    lab.serial = 0
    doc, files = lab.overzicht({"mso-testlab-html": (3, goed), "tweede": (1, inhoud("tweede"))})
    geweigerd("teruggezet", doc, sha(doc), files)                                         # ouder overzicht
    for kapot in (b"geen json", b'{"register": "eigen", "serial": 99, "definitions": [], "extra": 1}',
                  b'{"register": "ander", "serial": 99, "definitions": []}', b"[" * 5000,
                  json.dumps({"register": "eigen", "serial": 99, "definitions": [
                      {"id": "x", "version": 1, "sha256": "a" * 64, "path": "../../etc/passwd"}]}).encode()):
        geweigerd("overzicht", kapot, sha(kapot), {})
    assert [a for a, _, _ in lab.audit].count("definition.round_rejected") == 13


def test_een_ongewijzigde_ronde_bevestigt_alleen() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    lab.later(24)
    rapport = lab.ronde({"mso-testlab-html": (1, inhoud())})
    assert rapport["unchanged"] == ["mso-testlab-html"] and lab.stand() == {1: "actief"}
    assert lab.store.get("mso-testlab-html")["confirmed_at"] == lab.nu.isoformat()


# ------------------------------------------------------------------ quarantaine: één defecte raakt geen andere
def test_defecte_en_verdachte_definities_gaan_in_quarantaine_zonder_andere_te_raken() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud()), "tweede": (1, inhoud("tweede"))})
    lab.actief()
    vijandig = {naam: (VECTOREN / naam).read_bytes() for naam in (
        "def_script.yaml", "def_challenge.yaml", "def_objecttag.yaml", "alias_bom.yaml", "def_regex_catastrofaal.yaml",
        "def_lus.yaml", "def_te_veel_velden.yaml", "def_ongeldig.yaml")}
    bestanden: dict[str, tuple[int, bytes]] = {
        "mso-testlab-html": (2, vijandig["def_script.yaml"]),                              # defecte update
        "tweede": (2, inhoud("tweede", **{"selector: td.size": "selector: td.maat"})),     # gewone update
        "derde": (1, inhoud("vierde")),                                                    # id klopt niet (naamkaping)
    }
    for nr, naam in enumerate(vijandig):
        bestanden[f"kwaad-{nr}"] = (1, vijandig[naam])
    rapport = lab.ronde(bestanden)
    redenen = {q["id"]: q["reason"].split(":")[0] for q in rapport["quarantined"]}
    assert redenen == {"mso-testlab-html": "script", "derde": "naamkaping", "kwaad-0": "script", "kwaad-1": "challenge",
                       "kwaad-2": "objecttag", "kwaad-3": "alias", "kwaad-4": "regex", "kwaad-5": "sjabloon",
                       "kwaad-6": "te_groot", "kwaad-7": "ongeldige_yaml"}
    assert rapport["staged"] == ["tweede"] and rapport["refused"] == []
    assert lab.stand() == {1: "actief", 2: "quarantaine"}
    assert lab.m.definition_for("mso-testlab-html").version == 1          # de werkende versie blijft actief
    assert lab.m.definition_for("derde") is None and lab.m.definition_for("kwaad-0", canary=True) is None
    assert lab.store.get("kwaad-6")["versions"][0]["content"] == ""       # te groot: de inhoud wordt niet bewaard
    lab.actief()
    assert lab.m.definition_for("tweede").version == 2
    for def_id in ("mso-testlab-html", "kwaad-1"):                        # nooit vrij te geven: veiligheid of K8
        with pytest.raises(PermissionError):
            lab.m.release(def_id, 2 if def_id == "mso-testlab-html" else 1, "beheerder")
    assert lab.m.advance() == []                                          # quarantaine komt er niet vanzelf uit


def test_verdachte_wijziging_van_adres_of_inlog_wacht_op_een_beheerder() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    ander_adres = inhoud(**{"https://indexer.testlab.invalid/": "https://elders.testlab.invalid/"})
    rapport = lab.ronde({"mso-testlab-html": (2, ander_adres)})
    assert rapport["quarantined"] == [{"id": "mso-testlab-html", "reason": "verdachte_wijziging: links"}]
    met_inlog = inhoud(**{"type: public": "type: public\nlogin: {method: cookie, name: sid}"})
    rapport = lab.ronde({"mso-testlab-html": (3, met_inlog)})
    assert rapport["quarantined"][0]["reason"] == "verdachte_wijziging: login"
    assert lab.m.definition_for("mso-testlab-html").version == 1
    assert lab.m.release("mso-testlab-html", 3, "beheerder")["state"] == "staged"
    assert ("definition.released", "definition:mso-testlab-html") in [(a, t) for a, t, _ in lab.audit]
    lab.actief()
    assert lab.m.definition_for("mso-testlab-html").login == ("cookie", "sid")
    with pytest.raises(LookupError):
        lab.m.release("mso-testlab-html", 3, "beheerder")                 # staat niet meer in quarantaine


def test_herkomst_en_licentie_zijn_verplicht_per_definitie() -> None:
    lab = Lab()
    rapport = lab.ronde(
        {"zonder": (1, inhoud("zonder")), "gesloten": (1, inhoud("gesloten")), "goed": (1, inhoud("goed"))},
        zonder={"provenance": None}, gesloten={"provenance": {**HERKOMST, "license": "Proprietary"}})
    assert {q["id"]: q["reason"].split(":")[0] for q in rapport["quarantined"]} == {"zonder": "herkomst",
                                                                                   "gesloten": "licentie"}
    assert rapport["staged"] == ["goed"]
    for def_id in ("zonder", "gesloten"):
        with pytest.raises(PermissionError):
            lab.m.release(def_id, 1, "beheerder")
    kapot = json.dumps({"register": "eigen", "serial": 50, "definitions": [
        {"id": "x", "version": 1, "sha256": "a" * 64, "provenance": {"source": "ergens"}}]}).encode()
    with pytest.raises(U.RoundRejected):                                  # onvolledige herkomstregel: vorm klopt niet
        lab.m.run_round("eigen", kapot, sha(kapot), lambda e: b"")


def test_een_ander_register_kan_een_bestaande_definitie_niet_overnemen() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    kaping = inhoud(**{"https://indexer.testlab.invalid/": "https://kwaad.testlab.invalid/"})
    rapport = lab.ronde({"mso-testlab-html": (9, kaping), "nieuw": (1, inhoud("nieuw"))}, register="vreemd")
    assert rapport["refused"] == [
        {"id": "mso-testlab-html", "reason": "naamkaping: dit id hoort bij een ander register"}]
    assert rapport["staged"] == ["nieuw"]
    assert lab.stand() == {1: "actief"}
    assert lab.m.definition_for("mso-testlab-html").hosts == {"indexer.testlab.invalid"}


def test_intrekken_door_het_register() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud()), "tweede": (1, inhoud("tweede"))})
    lab.actief()
    rapport = lab.ronde({"mso-testlab-html": (1, inhoud()), "tweede": (1, inhoud("tweede"))},
                        tweede={"withdrawn": True})
    assert rapport["withdrawn"] == ["tweede"] and lab.stand("tweede") == {1: "ingetrokken"}
    assert lab.m.definition_for("tweede") is None and lab.m.definition_for("mso-testlab-html").version == 1
    assert lab.ronde({"mso-testlab-html": (1, inhoud())})["unchanged"] == ["mso-testlab-html"]   # mag nu ontbreken


# ------------------------------------------------------------------ kanarie-oordeel en automatische terugval
def test_slechte_kanarie_gaat_in_quarantaine_en_de_actieve_versie_blijft() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    lab.m.observe("mso-testlab-html", 1, ok=100, found=90)
    lab.ronde({"mso-testlab-html": (2, inhoud(**{"selector: td.size": "selector: td.maat"}))})
    lab.m.advance()
    lab.m.observe("mso-testlab-html", 2, ok=10, parse_errors=30)
    lab.later(U.CANARY_HOURS + 1)
    lab.m.advance()
    assert lab.stand() == {1: "actief", 2: "quarantaine"}
    versie2 = lab.m.overview()[0]["versions"][0]
    assert versie2["reason"].startswith("kanarie: onleesbare antwoorden") and versie2["releasable"] is True
    lab.m.observe("bestaat-niet", 1, ok=1)                                # onbekend: genegeerd, geen fout


def test_automatische_terugval_naar_de_vorige_versie_met_audit() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    lab.m.observe("mso-testlab-html", 1, ok=95, failed=5, found=80)
    lab.ronde({"mso-testlab-html": (2, inhoud(**{"selector: td.size": "selector: td.maat"}))})
    lab.actief()
    assert lab.stand() == {2: "actief", 1: "vorige"}
    lab.m.observe("mso-testlab-html", 2, ok=5, failed=2, found=5)
    assert lab.m.advance() == []                                          # te weinig metingen: geen oordeel
    lab.m.observe("mso-testlab-html", 2, ok=25, failed=28, found=25)
    assert lab.m.advance() == [{"id": "mso-testlab-html", "version": 2, "state": "quarantaine"},
                               {"id": "mso-testlab-html", "version": 1, "state": "actief"}]
    assert lab.m.definition_for("mso-testlab-html").version == 1
    assert [s for a, _, s in lab.audit if a == "definition.rollback"] == [
        "Definitie mso-testlab-html versie 1: actief (teruggezet na versie 2: beschikbaarheid gezakt onder de waarde "
        "van de vorige versie)"]
    assert lab.store.get("mso-testlab-html")["changelog"][0]["event"] == "actief"
    # vondstratio en handmatige terugval
    assert U.worse({"ok": 50, "failed": 0, "parse_errors": 0, "found": 10},
                   {"ok": 50, "failed": 0, "parse_errors": 0, "found": 40}).startswith("vondstratio")
    assert U.worse({"ok": 50, "failed": 0, "parse_errors": 0, "found": 38},
                   {"ok": 50, "failed": 0, "parse_errors": 0, "found": 40}) is None
    lab.m.release("mso-testlab-html", 2, "beheerder")
    lab.actief()
    assert lab.stand() == {2: "quarantaine", 1: "actief"}                 # de kanarie keurt de slechte versie weer af
    lab.m.release("mso-testlab-html", 2, "beheerder")
    for _ in range(2):                                                    # een beheerder zet haar toch door
        lab.m.promote("mso-testlab-html", 2, "beheerder")
    lab.m.rollback("mso-testlab-html", "beheerder", "geeft verkeerde titels")
    assert lab.stand() == {2: "quarantaine", 1: "actief"}
    with pytest.raises(LookupError):
        lab.m.rollback("mso-testlab-html", "beheerder", "nog eens")      # er is geen vorige versie meer


def test_na_de_bewakingstermijn_stopt_de_vergelijking_en_zonder_vorige_versie_volgt_alleen_quarantaine() -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    lab.later(U.WATCH_HOURS + 1)
    lab.m.advance()
    assert lab.store.get("mso-testlab-html")["versions"][0]["watch_until"] is None
    eerste = Lab()
    eerste.ronde({"mso-testlab-html": (1, inhoud())})
    eerste.actief()
    eerste.m.observe("mso-testlab-html", 1, ok=5, parse_errors=40)
    eerste.m.advance()
    assert eerste.stand() == {1: "quarantaine"} and eerste.m.definition_for("mso-testlab-html") is None


def test_verouderde_adapter_wordt_gemeld(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    record = lab.store.get("mso-testlab-html")
    assert lab.m.stale(record) == []
    lab.later(24 * (U.STALE_DAYS + 1))
    lab.m.observe("mso-testlab-html", 1, ok=10, parse_errors=15)
    monkeypatch.setattr(U.parser, "SCHEMA_VERSION", 2)
    assert lab.m.overview()[0]["stale"] == [
        "gekeurd onder een ouder schema", f"al meer dan {U.STALE_DAYS} dagen niet bevestigd door het register",
        "veel onleesbare antwoorden: de bron is mogelijk gewijzigd"]


def test_wat_niet_meer_door_de_keuring_komt_wordt_niet_meer_gebruikt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Een strengere interpreter na een upgrade: de actieve versie valt terug op de vorige die nog wel voldoet."""
    lab = Lab()
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    lab.actief()
    lab.ronde({"mso-testlab-html": (2, inhoud(**{'{name: dateparse, args: "2006-01-02"}': "{name: trim}"}))})
    lab.actief()
    lab.m._compiled.clear()
    echte = U.parser.parse
    monkeypatch.setattr(U.parser, "parse", lambda data, **kw: (_ for _ in ()).throw(
        U.DefinitionRejected("filter", "trim is vervallen")) if "name: trim" in str(data) else echte(data, **kw))
    lab.m.advance()
    assert lab.stand() == {2: "quarantaine", 1: "actief"} and lab.m.definition_for("mso-testlab-html").version == 1


def test_compatibiliteitsproef_en_fout_in_een_definitie_blijft_binnen_die_definitie(
        monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Lab()
    echte = U.compat

    def proef(defn: Any, **kw: Any) -> None:
        if defn.id == "stuk":
            raise EngineError("definition_limit", "budget")
        if defn.id == "ramp":
            raise RuntimeError("onverwacht")
        echte(defn, **kw)

    monkeypatch.setattr(U, "compat", proef)
    rapport = lab.ronde({"stuk": (1, inhoud("stuk")), "ramp": (1, inhoud("ramp")), "goed": (1, inhoud("goed"))})
    assert rapport["quarantined"] == [{"id": "stuk", "reason": "compatibiliteit: definition_limit"}]
    assert rapport["refused"] == [{"id": "ramp", "reason": "interne fout (RuntimeError)"}]
    assert rapport["staged"] == ["goed"] and lab.store.get("ramp") is None


# ------------------------------------------------------------------ goedgekeurde registers
def test_automatische_controle_verwerkt_alleen_een_vastgelegd_overzicht() -> None:
    lab = Lab()
    basis = "https://register.testlab.invalid/defs/"
    doc, files = lab.overzicht({"mso-testlab-html": (1, inhoud())}, mso_testlab_html={"path": "html/def.yml"})
    web = {basis + "overzicht.json": doc, basis + "html/def.yml": files["mso-testlab-html"]}
    gehaald: list[str] = []

    def download(url: str) -> bytes:
        gehaald.append(url)
        if url not in web:
            raise EngineError("unavailable", "weg")
        return web[url]

    for fout in ("http://register.testlab.invalid/o.json", "https://10.0.0.5/o.json", "https://localhost/o.json"):
        with pytest.raises(ValueError):
            lab.m.set_register("eigen", fout, "", "beheerder")
    with pytest.raises(ValueError):
        lab.m.set_register("Eigen Naam", basis + "overzicht.json", "", "beheerder")
    lab.m.set_register("eigen", basis + "overzicht.json", "", "beheerder")
    [status] = lab.m.check_registers(download)
    assert status == {"register": "eigen", "status": "wacht_op_vastlegging", "seen": sha(doc)}
    assert lab.store.records == {} and gehaald == [basis + "overzicht.json"]      # niet vastgelegd: niets gehaald
    lab.m.set_register("eigen", basis + "overzicht.json", sha(doc), "beheerder")
    [status] = lab.m.check_registers(download)
    assert status["status"] == "verwerkt" and status["report"]["staged"] == ["mso-testlab-html"]
    assert gehaald[-1] == basis + "html/def.yml"
    assert lab.m.check_registers(download)[0]["status"] == "ongewijzigd"
    web[basis + "overzicht.json"] = doc.replace(b'"serial": 1', b'"serial": 2')    # overgenomen kanaal: nieuw overzicht
    assert lab.m.check_registers(download)[0]["status"] == "wacht_op_vastlegging"
    del web[basis + "overzicht.json"]
    assert lab.m.check_registers(download)[0] == {"register": "eigen", "status": "fout", "reason": "unavailable"}
    assert lab.stand() == {1: "staged"} and lab.m.registers()["eigen"]["last_status"] == "fout"


def test_opslag_in_system_state_gebruikt_vaste_sleutels(monkeypatch: pytest.MonkeyPatch) -> None:
    """``StateStore`` zonder database: de sleutels en de vorm van de afspraak met ``MemoryStore``."""
    rijen: dict[str, Any] = {}
    monkeypatch.setattr(U.state, "get_state", lambda key, default=None: rijen.get(key, default))
    monkeypatch.setattr(U.state, "set_state", lambda key, value: rijen.__setitem__(key, json.loads(json.dumps(value))))
    store = U.StateStore()
    lab = Lab()
    lab.m.store = store
    monkeypatch.setattr(store, "all", lambda: [v for k, v in sorted(rijen.items()) if ":def:" in k])
    lab.ronde({"mso-testlab-html": (1, inhoud())})
    assert set(rijen) == {"indexer_definitions:def:mso-testlab-html", "indexer_definitions:meta"}
    assert store.get("mso-testlab-html")["versions"][0]["state"] == "staged"
    assert store.meta()["registers"]["eigen"]["serial"] == 1 and isinstance(U.MANAGER.store, U.StateStore)
