"""Typen van de orchestrator: de zoekvraag, een bevraagbare indexer, de uitslag per bron en het eindresultaat."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.contract import SearchQuery as EngineQuery
from mso.features.indexer_engine.errors import STATUSES as ENGINE_STATUSES
from mso.features.indexer_engine.ratelimit import RateSpec

ORIGINS = ("ui", "feed", "automatisering", "herstel", "diagnose")
# Eigen klassen naast die van S1: het verzoek ging uit maar is niet afgewacht, of is nooit vertrokken.
STATUSES = ENGINE_STATUSES + ("not_awaited", "not_started")
DECISION_OWNER = "mediaguard"


@dataclass(frozen=True)
class SearchRequest:
    kind: str = "search"                      # search | tvsearch | movie
    titles: tuple[str, ...] = ()              # titel en titelvarianten uit de vraag (MSO haalt zelf geen metagegevens)
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    absolute_episode: int | None = None       # anime zonder seizoen: als aflevering naar de bron, niet de koppeling in
    media_category: str | None = None         # movies | tv | movies-anime | tv-anime
    categories: tuple[int, ...] = ()
    protocols: frozenset[str] | None = None   # None = beide
    imdb_id: str | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    anidb_id: int | None = None
    tvmaze_id: int | None = None
    limit: int = 100
    origin: str = "ui"
    visited: tuple[str, ...] = ()             # knopen waar de vraag al langs kwam (kringkop)
    media_ref: str | None = None              # herstel: het item waarvoor gezocht wordt
    allow_cross_protocol: bool = False        # toegestaan alternatief: het andere protocol

    def __post_init__(self) -> None:
        if self.kind not in ("search", "tvsearch", "movie") or self.origin not in ORIGINS:
            raise ValueError("ongeldige zoekvraag: onbekende soort of herkomst")
        if not 1 <= self.limit <= 500:
            raise ValueError("ongeldige zoekvraag: limit buiten 1..500")

    def fingerprint(self) -> str:
        """Identiteit van de vraag (zonder herkomst of kringkop): sleutel van de cache en van lopende vragen."""
        parts = [self.kind, "/".join(sorted(t.strip().lower() for t in self.titles)), self.year, self.season,
                 self.episode, self.media_category, sorted(self.categories), sorted(self.protocols or ()),
                 (self.imdb_id or "").lower(), self.tmdb_id, self.tvdb_id, self.anidb_id, self.tvmaze_id, self.limit,
                 self.allow_cross_protocol, self.absolute_episode]
        return "|".join("" if p is None else str(p) for p in parts)


@dataclass
class Indexer:
    """Eén bevraagbare bron. ``run`` doet precies één zoekverzoek, herhaalt nooit en gooit een ``EngineError``."""

    source_id: str
    label: str
    protocol: str                              # usenet | torrent
    run: Callable[[EngineQuery], list[NormalizedRelease]] = field(repr=False)
    upstream: str = ""                         # genormaliseerd basisadres: hooguit één verzoek per bovenstroomse bron
    id_params: tuple[str, ...] = ()            # imdbid, tmdbid, tvdbid (capabilities)
    search_modes: tuple[str, ...] = ("search", "tvsearch", "movie")
    text_modes: tuple[str, ...] | None = None  # vormen die een zoekterm meesturen (None = alle search_modes)
    scopes: tuple[str, ...] = ("normal", "anime")
    free: bool = False
    limits: RateSpec = field(default_factory=RateSpec)
    timeout_s: float | None = None             # eigen grens van de bron; het profiel kan alleen korter maken
    enabled: bool = True
    unusable: str = ""                         # reden waarom de bron nu niet te bevragen is (bijv. geen adapter)
    owner_excluded: bool = False               # "eigen keuze" van de eigenaar
    via_engine: bool = False                   # loopt via ctx.fetch van S1: die telt zelf bij de stroomonderbreker
    spared: bool = False                       # Indexer Autopilot ontziet deze bron nu: achteraan in de rangorde
    autopilot_priority: int | None = None      # zoekvolgorde van de Autopilot (1 = eerst); None = geen


@dataclass(frozen=True)
class SourceScore:
    """Wat de planner van S5 nodig heeft voor één bron en één doelgroep."""

    score: float | None = None                 # None = nog geen gemeten prestaties (nooit 0)
    dims: dict[str, float] = field(default_factory=dict)  # gemeten dimensies: ondergrens (in proef: schatting)
    estimate: float | None = None
    lower: float | None = None
    in_trial: bool = False
    pinned: bool = False


@dataclass
class SourceOutcome:
    source_id: str
    label: str
    status: str
    count: int = 0                             # resultaten na koppeling op id
    latency_ms: int | None = None
    message: str = ""
    round: str = ""                            # eerste_keus | verkenning | terugval | ander_protocol
    priority: float | None = None
    match_basis: str = ""                      # id | titel_jaar | titel
    rejected: int = 0                          # verworpen bij de koppeling (ander id, andere titel of aflevering)

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"onbekende foutklasse: {self.status}")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Outcome:
    profile: str
    items: list[NormalizedRelease]
    sources: list[SourceOutcome]
    rounds: list[str] = field(default_factory=list)       # uitgevoerde ronden
    sufficient: bool = False                               # genoeg geschikte resultaten voor het profiel
    suitable: int = 0
    fallback_used: bool = False
    cached: bool = False
    budget: dict[str, Any] = field(default_factory=dict)
    not_selected: list[str] = field(default_factory=list)  # buiten de selectie of het zoekbudget gebleven
    decision_owner: str = DECISION_OWNER                   # MSO levert kandidaten; MediaGuard beslist

    def as_dict(self) -> dict[str, Any]:
        """Zonder ``download_url``: een bovenstrooms adres kan een sleutel bevatten en gaat nooit naar buiten."""
        items = []
        for r in self.items:
            d = r.as_dict()
            d.pop("download_url", None)
            items.append(d)
        return {"profile": self.profile, "items": items, "sources": [s.as_dict() for s in self.sources],
                "rounds": self.rounds, "sufficient": self.sufficient, "suitable": self.suitable,
                "fallback_used": self.fallback_used, "cached": self.cached, "budget": self.budget,
                "not_selected": self.not_selected, "decision_owner": self.decision_owner}
