"""S5-4: de uitleg is deterministisch, Nederlands en bevat alleen gemeten getallen (A §6.5)."""

from __future__ import annotations

from typing import Any

from mso.features.scoring import dimensions as D
from mso.features.scoring import explain
from mso.features.scoring.settings import DEFAULT_WEIGHTS

M = D.Measurement
MEASURED = {
    "uptime": M(n=200, s=188),
    "relevance": M(n=188, s=120),
    "download_success": M(n=3, s=3),
    "latency": M(n=200, value=0.93, detail={"median_ms": 8100, "p95_ms": 14000}),
    "api_quota": M(n=1, value=0.75, detail={"quota": 100, "used": 25}),
    "cost": M(n=40, value=0.8, detail={"free": False, "monthly_cents": 1000, "successes": 40,
                                       "per_success_cents": 25}),
    "category_support": M(n=1, value=0.5, detail={"categories": ["Films", "Series"], "of": 4}),
}


def build(in_trial: bool = False, measured: dict[str, M] | None = None) -> dict[str, Any]:
    data = MEASURED if measured is None else measured
    results = [D.evaluate(d, data.get(d.key), 0.9, 10) for d in D.DIMENSIONS]
    return explain.build(source_label="NZB Proef", category_label="Films", results=results,
                         weights=DEFAULT_WEIGHTS, window_days=14, history_days=90, in_trial=in_trial)


def test_zinnen_noemen_de_echte_meetwaarden() -> None:
    out = build()
    zin = {d["key"]: d["sentence"] for d in out["dimensions"]}
    assert len(zin) == 17
    assert zin["uptime"].startswith("Uptime: 188 van 200 zoekvragen beantwoord (94 %) in de laatste 14 dagen")
    assert "voorzichtige ondergrens" in zin["uptime"]
    assert "mediane responstijd 8100 ms (p95 14000 ms) over 200 zoekvragen" in zin["latency"]
    assert zin["api_quota"] == "API-quota: vandaag 25 van 100 zoekvragen gebruikt; 75 % ruimte over."
    assert "€ 10,00 per maand en 40 gelukte downloads in 14 dagen, dus € 0,25 per gelukte download" in zin["cost"]
    assert "ondersteunt 2 van 4 bibliotheekcategorieën (Films, Series)" in zin["category_support"]
    assert "Minder dan 5 metingen" in zin["download_success"]
    assert zin["duplicates"] == "Duplicaten: nog niet gemeten in dit venster; telt niet mee in de score."


def test_samenvatting_zegt_waarom_hoog_of_laag() -> None:
    out = build()
    assert out["basis"] == "ondergrens" and out["score"] == out["lower"] < out["estimate"]
    assert out["measured_dimensions"] == 7
    assert f"NZB Proef scoort {out['verdict']} voor Films: {round(out['score'] * 100)} van 100" in out["summary"]
    assert "op 7 van 17 gemeten dimensies" in out["summary"] and "Drukt het meest: " in out["summary"]
    assert 1 <= len(out["drags"]) <= 3
    assert all("Stond dit op 100 %" in d["sentence"] for d in out["drags"])
    assert out == build()  # deterministisch


def test_zonder_metingen_geen_score_en_geen_verzonnen_getal() -> None:
    out = build(measured={})
    assert out["score"] is None and out["lower"] is None and out["verdict"] == "onvoldoende gegevens"
    assert "telt niet als een lage score" in out["summary"] and out["drags"] == []
    assert all(d["estimate"] is None and "nog niet gemeten" in d["sentence"] for d in out["dimensions"])


def test_in_proef_telt_de_schatting_en_niet_de_ondergrens() -> None:
    few = {"uptime": M(n=4, s=4), "relevance": M(n=4, s=4)}
    proef, vast = build(True, few), build(False, few)
    assert proef["basis"] == "schatting" and proef["score"] == proef["estimate"] > vast["score"]
    assert "in proef" in proef["summary"]


def test_alleen_instellingsfeiten_zijn_geen_score() -> None:
    out = build(measured={"category_support": MEASURED["category_support"], "api_quota": MEASURED["api_quota"]})
    assert out["score"] is None and out["measured_dimensions"] == 2 and out["drags"] == []
    assert "nog geen gemeten prestaties" in out["summary"]


def test_verdict_en_opmaak() -> None:
    assert [explain.verdict(x) for x in (None, 0.8, 0.55, 0.54)] == ["onvoldoende gegevens", "hoog", "gemiddeld",
                                                                    "laag"]
    assert explain.euro(1234) == "€ 12,34" and explain.pct(0.945) == "94 %"
    quota = D.evaluate(D.BY_KEY["api_quota"], M(n=1, value=1.0, detail={"quota": 0, "used": 3}), 0.5, 10)
    assert explain.sentence(quota, 14) == "API-quota: geen daglimiet ingesteld; vandaag 3 zoekvragen gedaan."
    free = D.evaluate(D.BY_KEY["cost"], M(n=1, value=1.0, detail={"free": True}), 0.5, 10)
    assert explain.sentence(free, 14) == "Kosten: gratis bron."
    for ok, tail in ((True, "ondersteunt deze categorie."), (False, "ondersteunt deze categorie niet.")):
        r = D.evaluate(D.BY_KEY["category_support"], M(n=1, value=float(ok), detail={"supported": ok}), 0.5, 10)
        assert explain.sentence(r, 14).endswith(tail)
