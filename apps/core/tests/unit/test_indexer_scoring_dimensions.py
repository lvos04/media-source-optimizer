"""S5-1: zeventien dimensies, doelgroepen en de totaalscore (A §6.1–6.3). Zuiver rekenwerk."""

from __future__ import annotations

import pytest

from mso.features.scoring import dimensions as D
from mso.features.scoring.settings import DEFAULT_WEIGHTS

M = D.Measurement


def test_zeventien_dimensies_met_gewicht() -> None:
    assert [d.label for d in D.DIMENSIONS] == [
        "Uptime", "Zoeklatency", "API-betrouwbaarheid", "Resultaatkwaliteit", "Relevantie", "Unieke resultaten",
        "Categorienauwkeurigheid", "Downloadsucces", "Mislukte downloads", "Verdachte resultaten", "Duplicaten",
        "Bestandsbeschikbaarheid", "API-quota", "Historische prestaties", "Kosten", "Onderhoudsstatus",
        "Categorie-ondersteuning"]
    assert set(DEFAULT_WEIGHTS) == set(D.BY_KEY) and len(D.BY_KEY) == 17
    assert DEFAULT_WEIGHTS["uptime"] > DEFAULT_WEIGHTS["latency"]  # betrouwbaarheid boven snelheid


def test_doelgroepen() -> None:
    cats = D.categories(["nl", "en"])
    assert list(cats.values()) == ["Totaal", "Films", "Series", "Animefilms", "Animeseries", "4K", "Oudere releases",
                                   "Nieuwe releases", "Audiotaal NL", "Audiotaal EN", "Overige"]
    assert set(D.LIBRARY.values()) <= set(cats)


def test_niet_gemeten_dimensie_heeft_geen_getal() -> None:
    for m in (None, M(), M(n=3, value=None)):
        r = D.evaluate(D.BY_KEY["latency"], m, 0.5, 10)
        assert r["measured"] is False and r["estimate"] is None and r["lower"] is None and r["n"] == 0
    assert D.evaluate(D.BY_KEY["uptime"], M(), 0.5, 10)["measured"] is False


def test_verhouding_krijgt_schatting_en_ondergrens() -> None:
    r = D.evaluate(D.BY_KEY["uptime"], M(n=50, s=45), 0.5, 10)
    assert (r["successes"], r["n"], r["raw"]) == (45, 50, 0.9)
    assert r["estimate"] == pytest.approx(0.8333, abs=1e-4) and r["lower"] == pytest.approx(0.7402, abs=1e-4)
    assert r["sufficient"] is True
    assert D.evaluate(D.BY_KEY["uptime"], M(n=4, s=4), 0.5, 10)["sufficient"] is False


def test_waarde_dimensie_heeft_geen_interval() -> None:
    r = D.evaluate(D.BY_KEY["latency"], M(n=12, value=0.93, detail={"median_ms": 8000}), 0.5, 10)
    assert r["estimate"] == r["lower"] == 0.93 and r["detail"] == {"median_ms": 8000}


def _results(**values: float) -> list[dict]:
    return [{"key": k, "label": D.BY_KEY[k].label, "measured": True, "lower": v, "estimate": v}
            for k, v in values.items()]


def test_totaal_is_gewogen_meetkundig_gemiddelde_over_gemeten_dimensies() -> None:
    res = [*_results(uptime=0.81, latency=1.0), {"key": "cost", "label": "Kosten", "measured": False,
                                                 "lower": None, "estimate": None}]
    assert D.total(res, {"uptime": 1.0, "latency": 1.0, "cost": 5.0}) == pytest.approx(0.9)
    assert D.total(res, {"uptime": 3.0, "latency": 1.0}) == pytest.approx(0.81 ** 0.75, abs=1e-4)
    assert D.total(res, {"uptime": 0.0, "latency": 1.0}) == 1.0  # gewicht 0 telt niet mee


def test_niets_gemeten_geeft_geen_score_en_nul_blijft_eindig() -> None:
    assert D.total([], DEFAULT_WEIGHTS) is None
    assert D.total([{"key": "uptime", "label": "", "measured": False}], DEFAULT_WEIGHTS) is None
    assert D.total(_results(uptime=0.0), DEFAULT_WEIGHTS) == pytest.approx(D.FLOOR)


def test_drie_dimensies_die_het_meest_drukken() -> None:
    res = _results(uptime=0.5, latency=0.5, download_success=0.9, cost=0.95, relevance=1.0)
    drags = D.drags(res, DEFAULT_WEIGHTS)
    assert [d["key"] for d in drags] == ["uptime", "latency", "download_success"]
    assert all(d["score_if_perfect"] > d["score_now"] for d in drags)
    assert drags == D.drags(res, DEFAULT_WEIGHTS)  # deterministisch
