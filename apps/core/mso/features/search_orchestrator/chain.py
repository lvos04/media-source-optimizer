"""Kringregels (dreigingsmodel 4.16, ADR §10.3 punt 5). Zuiver; de bron-graaf van ``search/origin.py`` komt er in
de API-laag als extra controle bij.

1. Een vraag die al door deze knoop ging, of te veel hops heeft, wordt geweigerd.
2. Een vraag die via de feed binnenkwam gaat nooit naar Prowlarr en start nooit een herstelzoekopdracht.
3. MediaGuard, Sonarr en Radarr zijn nooit een zoekdoel, voor geen enkele herkomst.
4. Een bron die al in de keten staat wordt overgeslagen.
5. Per item loopt hooguit één herstelzoekopdracht tegelijk, en een zoekvraag start geen zoekvraag in zichzelf.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from mso.features.search_orchestrator.models import SearchRequest
from mso.features.search_orchestrator.profiles import RECOVERY

NEVER_A_TARGET = ("mediaguard", "sonarr", "radarr")
HUBS = ("prowlarr",)
MAX_HOPS = 2  # gelijk aan de standaard van search.max_hops


class Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message  # cycle_detected | hop_limit


def _node(source_id: str) -> str:
    return source_id.split(":", 1)[0].lower()


def admit(req: SearchRequest, profile_key: str, *, me: str = "mso", max_hops: int = MAX_HOPS) -> None:
    if me in req.visited:
        raise Refused("cycle_detected", f"Dit verzoek is al door {me} gegaan: {' → '.join((*req.visited, me))}")
    if len(req.visited) > max_hops:
        raise Refused("hop_limit", f"Maximaal {max_hops} hops; dit verzoek heeft er {len(req.visited)}")
    if profile_key == RECOVERY and req.origin != "herstel":
        raise Refused("cycle_detected", "Alleen de Recovery Engine start een herstelzoekopdracht; een feedvraag "
                      "of andere vraag doet dat nooit")


def may_start_recovery(req: SearchRequest) -> bool:
    """Mag het antwoord op deze vraag een herstel- of herzoekactie starten? Nooit voor een feedvraag (die kan zelf
    het gevolg van een herzoek zijn) en nooit vanuit een herstelzoekopdracht."""
    return req.origin not in ("feed", "herstel")


def target_refusal(req: SearchRequest, source_id: str, *, me: str = "mso") -> str:
    """Reden waarom deze bron voor deze vraag geen doel mag zijn; leeg = toegestaan."""
    node = _node(source_id)
    if node in NEVER_A_TARGET:
        return f"{node} is nooit een zoekdoel: MSO vraagt binnen een zoekvraag niet terug"
    if source_id == me or source_id in req.visited or node in req.visited:
        return f"{source_id} staat al in de keten ({' → '.join(req.visited) or me})"
    if node in HUBS and req.origin == "feed":
        return "Een feedvraag gaat nooit naar Prowlarr"
    return ""


class InFlight:
    """Lopende zoekvragen in dit proces: herstel per item, en nesting binnen dezelfde draad."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recovery: set[str] = set()
        self._local = threading.local()

    @contextmanager
    def enter(self, req: SearchRequest, profile_key: str) -> Iterator[None]:
        if getattr(self._local, "depth", 0):
            raise Refused("cycle_detected", "Een zoekvraag start geen nieuwe zoekvraag binnen zichzelf")
        key = (req.media_ref or req.fingerprint()) if profile_key == RECOVERY else None
        with self._lock:
            if key is not None:
                if key in self._recovery:
                    raise Refused("cycle_detected", "Voor dit item loopt al een herstelzoekopdracht")
                self._recovery.add(key)
        self._local.depth = 1
        try:
            yield
        finally:
            self._local.depth = 0
            if key is not None:
                with self._lock:
                    self._recovery.discard(key)

    @contextmanager
    def inside(self) -> Iterator[None]:
        """Markeer de draad die een bron bevraagt: een bron die in dit proces terugvraagt, wordt geweigerd."""
        self._local.depth = 1
        try:
            yield
        finally:
            self._local.depth = 0

    def recovery_running(self) -> int:
        with self._lock:
            return len(self._recovery)
