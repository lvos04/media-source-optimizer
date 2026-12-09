"""Deterministische Nederlandse uitleg (A §6.5): waarom scoort deze indexer hoog of laag?

Elke zin wordt opgebouwd uit de gemeten getallen zelf. Niets gemeten betekent dat de zin dat zegt; er wordt nooit
een getal ingevuld dat niet uit een meting komt.
"""

from __future__ import annotations

from typing import Any

from mso.features.scoring import dimensions as D

HIGH, MIDDLE = 0.8, 0.55


def pct(x: float) -> str:
    return f"{round(x * 100)} %"


def euro(cents: float) -> str:
    return "€ " + f"{cents / 100:.2f}".replace(".", ",")


def verdict(score: float | None) -> str:
    if score is None:
        return "onvoldoende gegevens"
    return "hoog" if score >= HIGH else "gemiddeld" if score >= MIDDLE else "laag"


def _value_sentence(r: dict[str, Any], days: int) -> str:
    d, label = r["detail"], r["label"]
    if r["key"] == "latency":
        return (f"{label}: mediane responstijd {d['median_ms']} ms (p95 {d['p95_ms']} ms) over {r['n']} "
                f"zoekvragen in de laatste {days} dagen.")
    if r["key"] == "api_quota":
        if not d["quota"]:
            return f"{label}: geen daglimiet ingesteld; vandaag {d['used']} zoekvragen gedaan."
        return f"{label}: vandaag {d['used']} van {d['quota']} zoekvragen gebruikt; {pct(r['raw'])} ruimte over."
    if r["key"] == "cost":
        if d.get("free"):
            return f"{label}: gratis bron."
        return (f"{label}: {euro(d['monthly_cents'])} per maand en {d['successes']} gelukte downloads in {days} "
                f"dagen, dus {euro(d['per_success_cents'])} per gelukte download.")
    if "supported" in d:  # category_support voor één doelgroep
        return f"{label}: ondersteunt deze categorie{'' if d['supported'] else ' niet'}."
    names = ", ".join(d["categories"]) or "geen"
    return f"{label}: ondersteunt {len(d['categories'])} van {d['of']} bibliotheekcategorieën ({names})."


def sentence(r: dict[str, Any], days: int) -> str:
    if not r["measured"]:
        return f"{r['label']}: nog niet gemeten in dit venster; telt niet mee in de score."
    if r["kind"] == "value":
        return _value_sentence(r, days)
    text = (f"{r['label']}: {r['successes']} van {r['n']} {D.BY_KEY[r['key']].counted} ({pct(r['raw'])}) in de "
            f"laatste {days} dagen; na krimp naar het groepsgemiddelde {pct(r['estimate'])}, voorzichtige "
            f"ondergrens {pct(r['lower'])}.")
    if not r["sufficient"]:
        text += f" Minder dan {D.MIN_SAMPLES} metingen: onvoldoende gegevens voor een stevig oordeel."
    return text


def build(*, source_label: str, category_label: str, results: list[dict[str, Any]], weights: dict[str, float],
          window_days: int, history_days: int, in_trial: bool) -> dict[str, Any]:
    """Uitlegobject voor één bron en één doelgroep."""
    basis = "estimate" if in_trial else "lower"
    lower, estimate = D.total(results, weights, "lower"), D.total(results, weights, "estimate")
    if not any(r["measured"] and r["kind"] == "ratio" for r in results):
        lower = estimate = None  # alleen instellingsfeiten (bereik, quotum, gratis) zijn nog geen prestatie
    score = estimate if in_trial else lower
    dims = [{**r, "weight": weights.get(r["key"], 0.0),
             "window_days": history_days if r["key"] == "history" else window_days,
             "sentence": sentence(r, history_days if r["key"] == "history" else window_days)} for r in results]
    drags = D.drags(results, weights, basis) if score is not None else []
    for d in drags:
        d["sentence"] = (f"{d['label']} drukt de score: nu {pct(d['value'])}. Stond dit op 100 %, dan ging de "
                         f"score van {round(d['score_now'] * 100)} naar {round(d['score_if_perfect'] * 100)}.")
    measured = [r for r in results if r["measured"] and weights.get(r["key"], 0.0) > 0]
    if score is None:
        summary = (f"{source_label} heeft voor {category_label} nog geen gemeten prestaties. Er is daarom geen "
                   "score; dat telt niet als een lage score.")
    else:
        best = max(measured, key=lambda r: (r[basis], r["key"]))
        how = (f"gerekend met de schatting omdat de bron in proef is (voorzichtige ondergrens {round(lower * 100)})"
               if in_trial else f"de voorzichtige ondergrens (schatting {round(estimate * 100)})")
        summary = (f"{source_label} scoort {verdict(score)} voor {category_label}: {round(score * 100)} van 100, "
                   f"{how}, op {len(measured)} van {len(D.DIMENSIONS)} gemeten dimensies. Sterkste punt: "
                   f"{best['label']} ({pct(best[basis])}).")
        if drags:
            summary += f" Drukt het meest: {drags[0]['label']} ({pct(drags[0]['value'])})."
    return {"score": score, "lower": lower, "estimate": estimate, "basis": "schatting" if in_trial else "ondergrens",
            "verdict": verdict(score), "measured_dimensions": len(measured), "summary": summary,
            "dimensions": dims, "drags": drags}
