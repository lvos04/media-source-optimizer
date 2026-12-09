"""Instellingen van de scoring (eigen pakket, patroon van ``features/search/settings.py``)."""

from __future__ import annotations

from typing import Any

from mso import settings_registry as sr
from mso.db import get_db

CAT = "indexers"
# Betrouwbaarheid weegt zwaarder dan snelheid (A §6.3).
DEFAULT_WEIGHTS: dict[str, float] = {
    "uptime": 3.0,
    "latency": 0.5,
    "api_reliability": 2.0,
    "result_quality": 1.0,
    "relevance": 2.0,
    "unique_results": 1.0,
    "category_accuracy": 1.0,
    "download_success": 3.0,
    "failed_downloads": 2.0,
    "suspicious": 2.0,
    "duplicates": 0.5,
    "file_availability": 2.0,
    "api_quota": 0.5,
    "history": 1.0,
    "cost": 1.0,
    "maintenance": 1.0,
    "category_support": 1.0,
}

sr.define("scoring.window_d", "Venster indexerscores", "int", 14, min=1, max=90, unit="d", category=CAT,
          help="Periode waarover de meetdimensies van een indexer worden berekend.")
sr.define("scoring.history_window_d", "Venster historische prestaties", "int", 90, min=14, max=400, unit="d",
          category=CAT, help="Langere periode voor de dimensie 'Historische prestaties' en de proefperiode.")
sr.define("scoring.prior_weight", "Gewicht van het groepsgemiddelde", "float", 10.0, min=1, max=100, category=CAT,
          advanced=True, help="Hoe zwaar het gemiddelde van vergelijkbare bronnen meetelt zolang een indexer "
          "weinig metingen heeft (krimp).")
sr.define("scoring.old_years", "Grens 'oudere releases'", "int", 5, min=1, max=30, unit="jaar", category=CAT)
sr.define("scoring.new_days", "Grens 'nieuwe releases'", "int", 30, min=1, max=365, unit="d", category=CAT)
sr.define("scoring.audio_languages", "Audiotalen met eigen score", "list", ["nl", "en"], category=CAT,
          help="Leeg = de vereiste audiotalen van het zoeken.")
sr.define("scoring.cost_reference_cents", "Referentiekosten per gelukte download", "int", 100, min=1,
          max=100_000, unit="cent", category=CAT, advanced=True,
          help="Bij dit bedrag per gelukte download is de kostendimensie 50 %.")
sr.define("scoring.pinned_sources", "Vastgezette indexers", "list", [], category=CAT,
          help="Bron-id's die de eigenaar bovenaan vastzet. De score blijft zichtbaar maar bepaalt de volgorde "
          "van deze bronnen niet.")
sr.define("scoring.trial_min_days", "Proefperiode: minimale duur", "int", 14, min=1, max=90, unit="d", category=CAT)
sr.define("scoring.trial_min_searches", "Proefperiode: minimaal aantal zoekvragen", "int", 50, min=5, max=5000,
          category=CAT)
sr.define("scoring.trial_traffic_pct", "Proefperiode: aandeel van het zoekverkeer", "int", 10, min=1, max=50,
          unit="%", category=CAT)
sr.define("scoring.trial_max_per_day", "Proefperiode: zoekvragen per dag", "int", 50, min=1, max=5000,
          category=CAT)
sr.define("scoring.trial_min_availability", "Proefperiode: drempel beschikbaarheid", "float", 0.8, min=0, max=1,
          category=CAT, advanced=True)
sr.define("scoring.trial_min_relevance", "Proefperiode: drempel relevantie", "float", 0.3, min=0, max=1,
          category=CAT, advanced=True)
sr.define("scoring.trial_min_clean", "Proefperiode: drempel verdachte resultaten", "float", 0.9, min=0, max=1,
          category=CAT, advanced=True, help="Minimale ondergrens van het aandeel resultaten zonder nep- of "
          "vals-positiefmelding.")
for _key, _default in DEFAULT_WEIGHTS.items():
    sr.define(f"scoring.weights.{_key}", f"Gewicht dimensie {_key}", "float", _default, min=0, max=10,
              category=CAT, advanced=True, help="0 = telt niet mee in de totaalscore.")


def load() -> dict[str, Any]:
    """Alle scoring-instellingen in één leesactie; sleutel zonder het voorvoegsel ``scoring.``."""
    keys = [k for k in sr.REGISTRY if k.startswith("scoring.")]
    values = {k: sr.REGISTRY[k].default for k in keys}
    for row in get_db().fetchall("SELECT key, value FROM settings WHERE key = ANY(%s)", (keys,)):
        values[row["key"]] = row["value"]
    out = {k.removeprefix("scoring."): v for k, v in values.items() if ".weights." not in k}
    out["weights"] = {k: float(values[f"scoring.weights.{k}"]) for k in DEFAULT_WEIGHTS}
    return out
