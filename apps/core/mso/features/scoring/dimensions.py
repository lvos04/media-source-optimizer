"""De zeventien meetdimensies, de doelgroepen en de totaalscore (A §6.1–6.3). Zuiver rekenwerk, geen database."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import exp, log
from typing import Any

from mso.features.scoring import intervals

MIN_SAMPLES = 5  # weergaveregel "onvoldoende gegevens" (bestaande grens uit indexers/reliability.py)
FLOOR = 0.001  # een ondergrens van 0 maakt het meetkundig gemiddelde niet onbepaald


@dataclass(frozen=True)
class Dimension:
    key: str
    label: str
    kind: str  # "ratio": successen uit waarnemingen, met interval; "value": gemeten waarde 0..1 zonder interval
    counted: str  # wat een succes is, voor de uitleg
    source_wide: bool = False  # eigenschap van de bron als geheel: geldt voor elke doelgroep


DIMENSIONS: tuple[Dimension, ...] = (
    Dimension("uptime", "Uptime", "ratio", "zoekvragen beantwoord"),
    Dimension("latency", "Zoeklatency", "value", "mediane responstijd"),
    Dimension("api_reliability", "API-betrouwbaarheid", "ratio", "zoekvragen zonder inlog- of categoriefout"),
    Dimension("result_quality", "Resultaatkwaliteit", "ratio",
              "resultaten met id, grootte, categorie en taal ingevuld"),
    Dimension("relevance", "Relevantie", "ratio", "beantwoorde zoekvragen met minstens één resultaat"),
    Dimension("unique_results", "Unieke resultaten", "ratio", "vondsten die geen andere actieve bron had"),
    Dimension("category_accuracy", "Categorienauwkeurigheid", "ratio", "resultaten in de gevraagde categorie"),
    Dimension("download_success", "Downloadsucces", "ratio", "downloads gelukt"),
    Dimension("failed_downloads", "Mislukte downloads", "ratio",
              "downloads zonder mislukking door verkeerde, afgekeurde of onbruikbare inhoud"),
    Dimension("suspicious", "Verdachte resultaten", "ratio", "resultaten zonder nep- of vals-positiefmelding"),
    Dimension("duplicates", "Duplicaten", "ratio", "resultaten die geen dubbel waren binnen dezelfde bron"),
    Dimension("file_availability", "Bestandsbeschikbaarheid", "ratio",
              "downloads waarvan de bestanden volledig beschikbaar waren"),
    Dimension("api_quota", "API-quota", "value", "ruimte in het dagquotum", source_wide=True),
    Dimension("history", "Historische prestaties", "ratio", "zoekvragen beantwoord over het lange venster",
              source_wide=True),
    Dimension("cost", "Kosten", "value", "kosten per gelukte download", source_wide=True),
    Dimension("maintenance", "Onderhoudsstatus", "ratio", "gezondheidscontroles in orde", source_wide=True),
    Dimension("category_support", "Categorie-ondersteuning", "value", "ondersteunde bibliotheekcategorieën"),
)
BY_KEY = {d.key: d for d in DIMENSIONS}

TOTAL = "totaal"
LIBRARY = {"movies": "films", "tv": "series", "movies-anime": "animefilms", "tv-anime": "animeseries"}
CATEGORIES: dict[str, str] = {
    TOTAL: "Totaal",
    "films": "Films",
    "series": "Series",
    "animefilms": "Animefilms",
    "animeseries": "Animeseries",
    "4k": "4K",
    "oud": "Oudere releases",
    "nieuw": "Nieuwe releases",
    "overig": "Overige",
}


def categories(languages: list[str]) -> dict[str, str]:
    """Alle doelgroepen: de vaste plus één per audiotaal (``audio:nl`` …)."""
    out = dict(CATEGORIES)
    overig = out.pop("overig")
    for lang in languages:
        out[f"audio:{lang}"] = f"Audiotaal {lang.upper()}"
    out["overig"] = overig
    return out


@dataclass
class Measurement:
    """Wat er gemeten is. ``n == 0`` betekent: niet gemeten, telt nergens in mee."""

    n: float = 0
    s: float = 0  # ratio: successen
    value: float | None = None  # value: de gemeten waarde 0..1
    detail: dict[str, Any] = field(default_factory=dict)

    def add(self, s: float, n: float) -> None:
        self.s += s
        self.n += n


def evaluate(dim: Dimension, m: Measurement | None, prior_mean: float, prior_weight: float) -> dict[str, Any]:
    """Eén dimensie: ruwe waarde, schatting (na krimp), ondergrens en ``n``."""
    out: dict[str, Any] = {"key": dim.key, "label": dim.label, "kind": dim.kind, "measured": False, "n": 0,
                           "successes": None, "raw": None, "estimate": None, "lower": None, "detail": {},
                           "sufficient": False}
    if m is None or m.n <= 0 or (dim.kind == "value" and m.value is None):
        return out
    out.update(measured=True, n=int(m.n), detail=m.detail)
    if dim.kind == "value":
        v = min(1.0, max(0.0, float(m.value)))  # type: ignore[arg-type]
        out.update(raw=round(v, 4), estimate=round(v, 4), lower=round(v, 4), sufficient=True)
        return out
    s = min(max(m.s, 0), m.n)
    est, low = intervals.bounds(s, m.n, prior_mean, prior_weight)
    out.update(successes=int(s), raw=round(s / m.n, 4), estimate=round(est, 4), lower=round(low, 4),
               prior_mean=round(prior_mean, 4), sufficient=m.n >= MIN_SAMPLES)
    return out


def total(results: list[dict[str, Any]], weights: dict[str, float], field_name: str = "lower") -> float | None:
    """Gewogen meetkundig gemiddelde over de gemeten dimensies. Niets gemeten: geen score (nooit 0)."""
    num = den = 0.0
    for r in results:
        w = weights.get(r["key"], 0.0)
        if r["measured"] and w > 0:
            num += w * log(max(FLOOR, r[field_name]))
            den += w
    return round(exp(num / den), 4) if den else None


def drags(results: list[dict[str, Any]], weights: dict[str, float], field_name: str = "lower") -> list[dict[str, Any]]:
    """De (hooguit drie) dimensies die de totaalscore het meest drukken, met de score als ze op 100 % stonden."""
    now = total(results, weights, field_name)
    out = []
    for r in results:
        w = weights.get(r["key"], 0.0)
        if not r["measured"] or w <= 0 or r[field_name] >= 1.0:
            continue
        perfect = [{**x, field_name: 1.0} if x["key"] == r["key"] else x for x in results]
        out.append({"key": r["key"], "label": r["label"], "value": r[field_name],
                    "pressure": round(-w * log(max(FLOOR, r[field_name])), 6),
                    "score_now": now, "score_if_perfect": total(perfect, weights, field_name)})
    out.sort(key=lambda d: (-d["pressure"], d["key"]))
    return out[:3]
