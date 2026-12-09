"""Zuiver beleid van het indexeronderhoud (architectuur §12): modus, risicoklasse, tijdelijke storing tegenover
permanente uitval, afkoeling, quotum, activeren per toegangsklasse en het oordeel over een experiment.
Zonder database."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mso.features.indexer_autopilot import policy as P
from mso.features.indexer_autopilot import settings

NU = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
CFG = {k: settings.sr.REGISTRY[settings.PREFIX + k].default for k in settings.KEYS}


def test_standaard_is_veilig_en_alle_vier_de_modi_bestaan() -> None:
    assert CFG["auto_manage_indexers"] is False and CFG["auto_manage_free_indexers"] is False
    assert CFG["mode"] == "advies"
    assert settings.MODES == ("alleen_lezen", "advies", "automatisch_veilig", "toestemming_nodig")
    assert settings.sr.REGISTRY[settings.PREFIX + "mode"].options == list(settings.MODES)


@pytest.mark.parametrize(("mode", "read_only", "stopped", "master", "verwacht"), [
    ("automatisch_veilig", False, False, True, "automatisch_veilig"),
    ("automatisch_veilig", True, False, True, "alleen_lezen"),      # alleen-lezen stand wint altijd
    ("automatisch_veilig", False, True, True, "advies"),            # noodstop: niets zelf uitvoeren
    ("automatisch_veilig", False, False, False, "advies"),          # hoofdschakelaar uit
    ("toestemming_nodig", False, True, True, "toestemming_nodig"),  # voorstellen lopen door
    ("toestemming_nodig", False, False, False, "advies"),
    ("toestemming_nodig", True, False, True, "alleen_lezen"),
    ("advies", False, False, True, "advies"),
    ("alleen_lezen", False, False, True, "alleen_lezen"),
])
def test_geldende_modus(mode: str, read_only: bool, stopped: bool, master: bool, verwacht: str) -> None:
    assert P.effective_mode(mode, read_only=read_only, stopped=stopped, master=master) == verwacht


@pytest.mark.parametrize(("risk", "mode", "verwacht"), [
    ("automatisch_veilig", "alleen_lezen", "waargenomen"),
    ("automatisch_veilig", "advies", "advies"),
    ("automatisch_veilig", "toestemming_nodig", "wacht_op_toestemming"),
    ("automatisch_veilig", "automatisch_veilig", "uitvoeren"),
    ("toestemming_nodig", "automatisch_veilig", "wacht_op_toestemming"),
    ("advies", "automatisch_veilig", "advies"),
    ("advies", "toestemming_nodig", "advies"),
])
def test_bestemming_van_een_beslissing(risk: str, mode: str, verwacht: str) -> None:
    assert P.disposition(risk, mode) == verwacht


def health(n: int, failures: int, uren_storing: float | None = None) -> dict[str, Any]:
    return {"n": n, "failures": failures,
            "failing_since": None if uren_storing is None else NU - timedelta(hours=uren_storing)}


@pytest.mark.parametrize(("meting", "verwacht"), [
    (health(9, 9, 100), "onvoldoende_data"),   # te weinig metingen: nooit een oordeel, hoe slecht ook
    (health(100, 10), "gezond"),
    (health(100, 49, 100), "gezond"),          # onder de drempel
    (health(100, 60, 2), "tijdelijk"),         # veel fouten, maar de reeks is kort
    (health(100, 60), "tijdelijk"),            # laatste antwoord was goed: de reeks is gebroken
    (health(100, 100, 23.9), "tijdelijk"),
    (health(100, 100, 24), "permanent"),
    (health(20, 15, 72), "permanent"),
])
def test_tijdelijke_storing_tegenover_permanente_uitval(meting: dict[str, Any], verwacht: str) -> None:
    assert P.classify(meting, CFG, NU) == verwacht


def test_drempels_zijn_instelbaar() -> None:
    meting = health(5, 5, 3)
    assert P.classify(meting, CFG, NU) == "onvoldoende_data"
    assert P.classify(meting, {**CFG, "min_samples": 5}, NU) == "tijdelijk"
    assert P.classify(meting, {**CFG, "min_samples": 5, "permanent_after_h": 3}, NU) == "permanent"
    assert P.classify(health(100, 30), {**CFG, "transient_ratio_pct": 30}, NU) == "tijdelijk"


def test_afkoeling_en_wijzigingsvenster() -> None:
    st: dict[str, Any] = {"last_change_at": None, "changes": []}
    assert P.flap_guard(st, CFG, NU) is None
    st["last_change_at"] = NU - timedelta(minutes=119)
    assert "afkoeling" in (P.flap_guard(st, CFG, NU) or "")
    st["last_change_at"] = NU - timedelta(minutes=120)
    assert P.flap_guard(st, CFG, NU) is None
    st["changes"] = [(NU - timedelta(hours=h)).isoformat() for h in (30, 20, 10, 3)]
    assert "maximum" in (P.flap_guard(st, CFG, NU) or "")       # drie binnen 24 uur
    assert P.flap_guard(st, {**CFG, "max_changes_per_window": 4}, NU) is None
    assert P.flap_guard(st, {**CFG, "window_h": 8}, NU) is None  # korter venster: nog maar één wijziging


def test_quotumdruk() -> None:
    assert P.quota_pressure({"used": 90, "limit": 100}, CFG) is True
    assert P.quota_pressure({"used": 89, "limit": 100}, CFG) is False
    assert P.quota_pressure({"used": 5000, "limit": 0}, CFG) is False  # 0 = geen dagquotum
    assert P.quota_pressure(None, CFG) is False


@pytest.mark.parametrize(("klasse", "gekozen", "verwacht"), [
    ("K1", False, "automatisch_veilig"),
    ("K2", False, None), ("K2", True, "automatisch_veilig"),
    ("K3", True, "automatisch_veilig"), ("K7", False, None), ("K7", True, "automatisch_veilig"),
    ("K4", False, None), ("K4", True, "toestemming_nodig"),   # betaald: nooit zonder toestemming
    ("K5", True, None), ("K6", True, None),
    ("K8", False, None), ("K8", True, None),                  # geblokkeerd: nooit
    ("K9", True, None), (None, True, None),
])
def test_activeren_per_toegangsklasse(klasse: str | None, gekozen: bool, verwacht: str | None) -> None:
    assert P.activation_risk({"access_class": klasse, "approved": gekozen}) == verwacht


def test_door_de_eigenaar_uitgezet_of_onbekend_wordt_nooit_geactiveerd() -> None:
    assert P.activation_risk({"access_class": "K1", "approved": True, "owner_disabled": True}) is None
    assert P.activation_risk(None) is None


@pytest.mark.parametrize(("voor", "na", "verwacht"), [
    ({"n": 100, "failures": 10}, {"n": 100, "failures": 30}, "slechter"),          # 90 % → 70 %
    ({"n": 100, "failures": 10}, {"n": 100, "failures": 18}, "behouden"),          # daling onder de 10 %
    ({"n": 100, "failures": 10}, {"n": 100, "failures": 0}, "behouden"),
    ({"n": 100, "failures": 10}, {"n": 5, "failures": 5}, "onvoldoende_data"),     # nooit terugdraaien op gokwerk
    ({"n": 0, "failures": 0}, {"n": 100, "failures": 50}, "onvoldoende_data"),
])
def test_oordeel_over_een_experiment(voor: dict[str, int], na: dict[str, int], verwacht: str) -> None:
    assert P.experiment_verdict(voor, na, CFG) == verwacht


def test_migratie_heeft_een_volledig_op_en_neer_deel() -> None:
    tekst = (Path(settings.__file__).parents[2] / "migrations" / "0760_indexer_autopilot.sql").read_text("utf-8")
    op, neer = tekst.split("-- migrate:up", 1)[1].split("-- migrate:down", 1)
    gemaakt = re.findall(r"CREATE TABLE (\w+)", op)
    assert gemaakt == ["indexer_autopilot_state", "indexer_autopilot_cycles", "indexer_autopilot_actions",
                       "indexer_autopilot_inbox"]
    assert re.findall(r"DROP TABLE (\w+);", neer) == gemaakt[::-1]      # alles wat erbij kwam gaat er ook weer af
    assert not re.search(r"\b(DROP|ALTER|DELETE|TRUNCATE|UPDATE)\b", op)  # alleen toevoegend
    for modus in settings.MODES:                                         # de vier modi staan ook in de tabel
        assert f"'{modus}'" in op
