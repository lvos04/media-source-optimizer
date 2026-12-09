"""Instellingen van het indexeronderhoud. Door het pakket geïmporteerd, zodat de sleutels altijd bestaan."""

from __future__ import annotations

from typing import Any

from mso import settings_registry as sr
from mso.db import get_db

PREFIX = "indexer_autopilot."
MODES = ("alleen_lezen", "advies", "automatisch_veilig", "toestemming_nodig")


def _define(key: str, label: str, type_: str, default: Any, **kw: Any) -> None:
    sr.define(PREFIX + key, label, type_, default, category="indexers", **kw)


_define("auto_manage_indexers", "Laat MSO mijn indexers automatisch beheren", "bool", False,
        risk="automatisch_veilig",
        help="Hoofdschakelaar. Uit: MSO geeft hooguit advies en wijzigt geen indexer. Aan: MSO handelt binnen de "
        "gekozen modus, nooit in de alleen-lezen stand, tijdens een pauze of bij een open noodrem.")
_define("auto_manage_free_indexers", "Ontdek, test en beheer automatisch alle geschikte gratis indexers", "bool",
        False, risk="automatisch_veilig",
        help="Goedgekeurde gratis bronnen uit de ontdekking worden na hun proef geactiveerd. Geblokkeerde bronnen "
        "(K8) nooit; betaalde bronnen nooit zonder jouw toestemming.")
_define("mode", "Modus van het indexeronderhoud", "enum", "advies", options=list(MODES),
        option_labels={"alleen_lezen": "Alleen lezen", "advies": "Advies", "automatisch_veilig": "Automatisch veilig",
                       "toestemming_nodig": "Toestemming nodig"},
        help="Alleen lezen: alleen meten. Advies: beslissingen vastleggen zonder uit te voeren. Automatisch veilig: "
        "omkeerbare handelingen zelf uitvoeren. Toestemming nodig: elke handeling wacht op jouw akkoord.")
_define("min_samples", "Minimaal aantal metingen voor een oordeel", "int", 10, min=1, max=10000,
        help="Met minder metingen in het venster verandert MSO niets aan een bron.")
_define("window_h", "Meet- en wijzigingsvenster", "int", 24, min=1, max=720, unit="u")
_define("transient_ratio_pct", "Aandeel mislukte verzoeken dat als storing telt", "int", 50, min=1, max=100, unit="%")
_define("permanent_after_h", "Ononderbroken storing tot permanente uitval", "int", 24, min=1, max=720, unit="u",
        help="Korter is een tijdelijke storing: de bron wordt dan alleen ontzien, niet uitgeschakeld.")
_define("cooldown_min", "Afkoeling na een wijziging aan een bron", "int", 120, min=1, max=10080, unit="min",
        help="Binnen deze tijd wijzigt MSO dezelfde bron niet opnieuw; dat voorkomt omslaan bij incidentele storingen.")
_define("max_changes_per_window", "Maximaal aantal wijzigingen per bron in het venster", "int", 3, min=1, max=50)
_define("retest_interval_min", "Uitgeschakelde bron hertesten elke", "int", 60, min=5, max=10080, unit="min")
_define("recover_ok", "Goede hertests tot heractiveren", "int", 2, min=1, max=20)
_define("quota_guard_pct", "Bron ontzien vanaf dit deel van het dagquotum", "int", 90, min=1, max=100, unit="%")
_define("unsafe_max_pct", "Aandeel verdachte resultaten tot blokkeren", "int", 20, min=1, max=100, unit="%")
_define("experiment_eval_h", "Meetperiode van een optimalisatie-experiment", "int", 24, min=1, max=336, unit="u")
_define("experiment_min_drop_pct", "Verslechtering tot automatisch terugdraaien", "int", 10, min=1, max=100, unit="%")

KEYS = tuple(k.removeprefix(PREFIX) for k in sr.REGISTRY if k.startswith(PREFIX))


def load() -> dict[str, Any]:
    """Alle instellingen in één leesactie; sleutel zonder het voorvoegsel ``indexer_autopilot.``."""
    values = {PREFIX + k: sr.REGISTRY[PREFIX + k].default for k in KEYS}
    for row in get_db().fetchall("SELECT key, value FROM settings WHERE key = ANY(%s)", (list(values),)):
        values[row["key"]] = row["value"]
    return {k.removeprefix(PREFIX): v for k, v in values.items()}
