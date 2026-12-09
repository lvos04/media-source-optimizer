"""Contract met de Recovery Engine (architectuur §7.5). De Recovery Engine vraagt kandidaten; de orchestrator zoekt
met het profiel ``herstelzoekopdracht`` en onderzoekt bij te weinig geschikte resultaten binnen zijn zoekbudget zelf
de toegestane alternatieve bronnen (lager gerangschikte bronnen en, als de vrager het toestaat, het andere protocol).

Grenzen: dit levert alleen kandidaten. Wat geschikt is bepaalt de vrager met ``suitable`` (de kwaliteitseisen van
MediaGuard, nooit versoepeld); verzenden, importeren en de definitieve kwaliteitsbeslissing blijven bij MediaGuard
en de bestaande herstelroute. Een feedvraag kan dit nooit starten (``chain.admit``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from mso.domain.release import NormalizedRelease
from mso.features.search_orchestrator.models import Indexer, Outcome, SearchRequest, SourceScore
from mso.features.search_orchestrator.profiles import RECOVERY
from mso.features.search_orchestrator.service import ORCHESTRATOR, Orchestrator


def find_candidates(req: SearchRequest, indexers: list[Indexer], *, media_ref: str,
                    suitable: Callable[[NormalizedRelease], bool],
                    scores: Mapping[str, SourceScore] | None = None, weights: Mapping[str, float] | None = None,
                    allow_cross_protocol: bool = True, orchestrator: Orchestrator = ORCHESTRATOR,
                    **kw: Any) -> Outcome:
    """Kandidaten voor één herstelitem. Per item loopt hooguit één herstelzoekopdracht tegelijk; een tweede wordt
    geweigerd met ``chain.Refused`` (de idempotentie per item en tijdvenster van de Recovery Engine blijft daarnaast
    gelden). ``Outcome.sufficient`` zegt of er genoeg geschikte kandidaten zijn; kiezen doet de vrager niet hier."""
    if not media_ref:
        raise ValueError("een herstelzoekopdracht hoort bij een item (media_ref)")
    req = replace(req, origin="herstel", media_ref=media_ref, allow_cross_protocol=allow_cross_protocol)
    return orchestrator.search(RECOVERY, req, indexers, scores, weights, suitable=suitable, **kw)
