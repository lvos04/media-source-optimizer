"""Instellingen van de ontdekking. Door elk bestand van dit pakket geïmporteerd, zodat de sleutels altijd bestaan."""

from __future__ import annotations

from mso import settings_registry as sr

PREF_FREE_AUTO = "gratis_zelf"
PREF_FREE_FIRST = "gratis_eerst_advies"
PREF_MANUAL = "zelf_kiezen"

sr.define(
    "indexers.onboarding_preference",
    "Indexers ontdekken en beheren",
    "enum",
    PREF_FREE_AUTO,
    options=[PREF_FREE_AUTO, PREF_FREE_FIRST, PREF_MANUAL],
    option_labels={
        PREF_FREE_AUTO: "Alleen gratis, regel het zelf",
        PREF_FREE_FIRST: "Gratis eerst, vertel me wanneer betalen loont",
        PREF_MANUAL: "Ik kies alles zelf",
    },
    category="indexers",
    help="Ontdek, test en beheer automatisch alle geschikte gratis indexers. Open bronnen worden zelf beproefd en "
    "geactiveerd; een account, sleutel, betaling of akkoord met voorwaarden vraagt MSO altijd aan jou.",
)
sr.define(
    "discovery.enabled",
    "Periodieke ontdekking",
    "bool",
    True,
    category="indexers",
    help="MSO zoekt alleen binnen vertrouwde catalogi, nooit vrij op internet.",
)
sr.define(
    "discovery.interval_h",
    "Ontdekking elke",
    "int",
    24,
    min=1,
    max=720,
    unit="u",
    category="indexers",
)
sr.define(
    "discovery.trial_days",
    "Proefperiode van een nieuwe indexer",
    "int",
    7,
    min=1,
    max=60,
    unit="d",
    category="indexers",
)
sr.define(
    "discovery.trial_min_ok",
    "Goede controles nodig voor activeren",
    "int",
    3,
    min=1,
    max=50,
    category="indexers",
    advanced=True,
)
sr.define(
    "discovery.failures_before_disable",
    "Mislukte controles tot tijdelijk uitzetten",
    "int",
    3,
    min=1,
    max=50,
    category="indexers",
    advanced=True,
    help="Een gratis bron die zo vaak achter elkaar faalt gaat terug naar proef (uit voor zoekvragen) en komt "
    "vanzelf terug na een goede controle. De laatste werkende bron van een protocol blijft altijd aan.",
)
