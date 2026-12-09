"""Instellingen van de orchestrator (patroon van ``features/scoring/settings.py``)."""

from __future__ import annotations

from mso import settings_registry as sr
from mso.features.search_orchestrator.profiles import DEFAULT, PROFILES

sr.define("orchestrator.default_profile", "Standaard zoekprofiel", "enum", DEFAULT, options=list(PROFILES),
          option_labels={p.key: p.label for p in PROFILES.values()}, category="indexers",
          help="Het profiel voor een zoekproef zonder eigen keuze. Elk profiel heeft een eigen zoekbudget.")
sr.define("orchestrator.max_sources", "Bronnen per zoekvraag (maximum)", "int", 16, min=1, max=32,
          category="indexers", advanced=True,
          help="Bovengrens voor elk profiel: het aantal bevraagde bronnen groeit niet mee met het aantal indexers.")
