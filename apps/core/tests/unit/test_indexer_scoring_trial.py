"""S5-3: gecontroleerde proefperiode (A §6.4)."""

from __future__ import annotations

from typing import Any

from mso.features.scoring import trial

CFG: dict[str, Any] = {"trial_min_days": 14, "trial_min_searches": 50, "trial_traffic_pct": 10,
                       "trial_max_per_day": 50, "trial_min_availability": 0.8, "trial_min_relevance": 0.3,
                       "trial_min_clean": 0.9}
GOOD: dict[str, Any] = {"availability": 0.9, "relevance": 0.6, "clean": 0.95, "blocked": False, "cfg": CFG}


def status(**kw: Any) -> str:
    return trial.evaluate(**{**GOOD, **kw})["status"]


def test_te_jong_of_te_weinig_zoekvragen_blijft_in_proef_zonder_straf() -> None:
    r = trial.evaluate(**{**GOOD, "age_days": 3.5, "searches": 7, "availability": 0.1})
    assert r["status"] == trial.TRIAL
    assert "3 van minstens 14 dagen" in r["reason"] and "7 van minstens 50 zoekvragen" in r["reason"]
    assert "verlaagt de score niet" in r["reason"]
    assert status(age_days=20, searches=49) == trial.TRIAL
    assert status(age_days=13.9, searches=500) == trial.TRIAL


def test_promotie_bij_drempels() -> None:
    assert status(age_days=14, searches=50) == trial.PROMOTED
    assert status(age_days=14, searches=50, clean=None) == trial.PROMOTED  # niets te verwijten zonder grabs


def test_een_keer_verlengen_en_daarna_afwijzen_met_reden() -> None:
    r = trial.evaluate(**{**GOOD, "age_days": 15, "searches": 80, "availability": 0.62})
    assert r["status"] == trial.EXTENDED
    assert "ondergrens uptime 62 % ligt onder de drempel 80 %" in r["reason"]
    r = trial.evaluate(**{**GOOD, "age_days": 28, "searches": 80, "clean": 0.5})
    assert r["status"] == trial.REJECTED and "verdachte resultaten 50 %" in r["reason"]
    assert status(age_days=40, searches=80, relevance=None) == trial.REJECTED


def test_wachtstand_of_quarantaine_promoveert_nooit() -> None:
    for age in (14, 28, 400):
        assert status(age_days=age, searches=5000, blocked=True) == trial.TRIAL


def test_budget_is_hooguit_het_percentage_en_het_dagmaximum() -> None:
    assert trial.budget(100, 0, CFG) == 10
    assert trial.budget(100, 4, CFG) == 6
    assert trial.budget(9, 0, CFG) == 0
    assert trial.budget(10_000, 0, CFG) == 50
    assert trial.budget(100, 99, CFG) == 0


def test_verkenning_kiest_het_breedste_interval() -> None:
    cands = [{"source_id": "b", "estimate": 0.9, "lower": 0.8}, {"source_id": "a", "estimate": 0.9, "lower": 0.5},
             {"source_id": "c", "estimate": 0.7, "lower": 0.3}]
    assert trial.pick(cands) == "a" and trial.pick(cands[::-1]) == "a"
    assert trial.pick([*cands, {"source_id": "z", "estimate": None, "lower": None}]) == "z"
    assert trial.pick([]) is None
