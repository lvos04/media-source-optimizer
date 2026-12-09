"""De zeven zoekprofielen. Een profiel legt vast hoeveel bronnen, hoeveel tijd en hoeveel verzoeken een zoekvraag
mag kosten, wanneer er genoeg is, en welke S5-dimensies zwaarder wegen bij de bronkeuze."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    purpose: str
    top_k: int                  # bronnen in de eerste ronde
    fanout: int                 # tegelijk binnen één zoekvraag
    time_budget_s: float        # zoekbudget: tijd voor de hele zoekvraag
    source_timeout_s: float     # grens per indexer
    max_requests: int           # zoekbudget: uitgaande verzoeken, terugval inbegrepen
    min_results: int            # minder geschikte resultaten dan dit: terugval naar alternatieve bronnen
    stop_after: int = 0         # vroeg stoppen bij dit aantal geschikte resultaten (0 = alles afwachten)
    fallback_k: int = 4         # extra bronnen per terugvalronde
    quota_reserve: float = 0.0  # deel van het dagquotum dat dit profiel laat staan voor ander verkeer
    cache_ttl_s: int = 300      # 0 = nooit uit de cache
    free_first: bool = False    # betaalde bronnen pas in de terugval
    cross_protocol: bool = False  # mag (als de vraag het toestaat) het andere protocol proberen
    exploration: int = 0        # proefbronnen per zoekvraag (S5 §6.4)
    emphasis: Mapping[str, float] = field(default_factory=dict)  # vermenigvuldiger op het S5-gewicht per dimensie

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "emphasis": dict(self.emphasis)}


PROFILES: dict[str, Profile] = {p.key: p for p in (
    Profile("snelste_resultaat", "Snelste resultaat", "Zo snel mogelijk een bruikbaar antwoord; stopt bij de eerste "
            "vondst.", top_k=6, fanout=6, time_budget_s=6, source_timeout_s=4, max_requests=8, min_results=1,
            stop_after=1, fallback_k=2, cache_ttl_s=120, emphasis={"latency": 6.0, "uptime": 2.0}),
    Profile("beste_kwaliteit", "Beste kwaliteit", "Bronnen met de beste resultaat- en downloadkwaliteit; wacht alle "
            "antwoorden af.", top_k=10, fanout=10, time_budget_s=20, source_timeout_s=12, max_requests=14,
            min_results=5, emphasis={"result_quality": 3.0, "download_success": 2.0, "suspicious": 2.0,
                                     "failed_downloads": 2.0, "file_availability": 2.0}),
    Profile("maximale_dekking", "Maximale dekking", "Zo veel mogelijk verschillende vondsten, ook van bronnen in "
            "proef.", top_k=16, fanout=16, time_budget_s=30, source_timeout_s=15, max_requests=24, min_results=10,
            fallback_k=8, exploration=2,
            emphasis={"unique_results": 3.0, "relevance": 2.0, "category_support": 2.0}),
    Profile("laagste_kosten", "Laagste kosten", "Eerst gratis bronnen; betaalde alleen als dat te weinig oplevert.",
            top_k=8, fanout=8, time_budget_s=20, source_timeout_s=10, max_requests=12, min_results=3,
            free_first=True, emphasis={"cost": 6.0}),
    Profile("minimaal_api_verbruik", "Minimaal API-verbruik", "Eén bron tegelijk, stopt bij de eerste vondst en "
            "laat quotum staan.", top_k=2, fanout=1, time_budget_s=20, source_timeout_s=8, max_requests=3,
            min_results=1, stop_after=1, fallback_k=1, quota_reserve=0.2, cache_ttl_s=1800,
            emphasis={"api_quota": 5.0, "relevance": 3.0, "uptime": 2.0}),
    Profile("gebalanceerd", "Gebalanceerd", "De standaard: de best scorende bronnen voor de doelgroep.", top_k=8,
            fanout=8, time_budget_s=12, source_timeout_s=8, max_requests=12, min_results=3, exploration=1),
    Profile("herstelzoekopdracht", "Herstelzoekopdracht", "Vervanger zoeken voor de Recovery Engine: ruim "
            "tijdbudget, breed, ook het andere protocol; MediaGuard beslist over de kwaliteit.", top_k=10, fanout=6,
            time_budget_s=45, source_timeout_s=15, max_requests=20, min_results=3, fallback_k=6, quota_reserve=0.1,
            cache_ttl_s=0, cross_protocol=True,
            emphasis={"download_success": 3.0, "file_availability": 3.0, "failed_downloads": 2.0}),
)}
DEFAULT = "gebalanceerd"
RECOVERY = "herstelzoekopdracht"


def get(key: str) -> Profile:
    if key not in PROFILES:
        raise KeyError(f"onbekend zoekprofiel: {key}")
    return PROFILES[key]
