"""Routes onder ``/api/v1/search-orchestrator`` (bestaande aanmelding, rollen, CSRF en audit).

Viewer leest (profielen, status, budget, cache), operator doet een zoekproef, beheerder leegt de cache. GET wijzigt
niets. Buiten de OpenAPI-export: dat gedeelde bestand wordt in golf 2 door één schrijver bijgewerkt."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from mso import settings_registry as sr
from mso.audit import audit
from mso.auth import Principal, require
from mso.features.search import origin
from mso.features.search_orchestrator import chain, planner, profiles, sources
from mso.features.search_orchestrator import settings as _settings  # noqa: F401 - definieert de instellingen
from mso.features.search_orchestrator.matching import clean_request
from mso.features.search_orchestrator.models import STATUSES, SearchRequest
from mso.features.search_orchestrator.service import ORCHESTRATOR
from mso.security import limiter

router = APIRouter(prefix="/api/v1/search-orchestrator", tags=["search-orchestrator"], include_in_schema=False)
TRIALS_PER_MIN = 6  # dure route: eigen limiet per persoon


class TrialSearch(BaseModel):
    profile: str | None = None
    kind: Literal["search", "tvsearch", "movie"] = "search"
    q: str = Field("", max_length=300)
    titles: list[str] = Field(default_factory=list, max_length=10)
    year: int | None = Field(None, ge=1880, le=2200)
    season: int | None = Field(None, ge=0, le=999)
    episode: int | None = Field(None, ge=0, le=99999)
    media_category: Literal["movies", "tv", "movies-anime", "tv-anime"] | None = None
    categories: list[int] = Field(default_factory=list, max_length=50)
    protocols: list[Literal["usenet", "torrent"]] | None = None
    imdb_id: str | None = Field(None, max_length=12)
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    anidb_id: int | None = None
    tvmaze_id: int | None = None
    limit: int = Field(50, ge=1, le=200)
    dry_run: bool = False  # alleen plannen: er gaat geen verzoek naar een bron


@router.get("")
def status(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return {**ORCHESTRATOR.status(), "statuses": list(STATUSES), "default_profile": _default_profile()}


@router.get("/profiles")
def list_profiles(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return {"default": _default_profile(), "items": [p.as_dict() for p in profiles.PROFILES.values()]}


@router.get("/budget")
def budget(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return ORCHESTRATOR.status()["budget"]


@router.get("/cache")
def cache_stats(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    return ORCHESTRATOR.cache.stats()


@router.post("/cache/clear")
def cache_clear(principal: Principal = Depends(require("admin"))) -> dict[str, Any]:
    removed = ORCHESTRATOR.cache.clear()
    audit(principal.actor, "search_orchestrator.cache_clear", f"Zoekcache geleegd ({removed} antwoorden)")
    return {"removed": removed}


@router.post("/trial-search")
def trial_search(body: TrialSearch, principal: Principal = Depends(require("operator"))) -> dict[str, Any]:
    """Zoekproef: een echte zoekvraag via de orchestrator, of met ``dry_run`` alleen het plan. Een herstelzoekopdracht
    is hier alleen als plan te bekijken: uitvoeren doet de Recovery Engine."""
    ok, wait = limiter.hit("search_orchestrator.trial", principal.actor, TRIALS_PER_MIN, 60)
    if not ok:
        raise HTTPException(429, detail=f"Te veel zoekproeven; wacht {int(wait) + 1} s")
    key = body.profile or _default_profile()
    if key not in profiles.PROFILES:
        raise HTTPException(422, detail=f"Onbekend zoekprofiel '{key}'")
    recovery = key == profiles.RECOVERY
    if recovery and not body.dry_run:
        raise HTTPException(422, detail="Een herstelzoekopdracht start alleen de Recovery Engine; gebruik dry_run "
                            "om het plan te bekijken")
    titles = [t for t in ([body.q, *body.titles]) if t.strip()]
    try:
        req = clean_request(SearchRequest(
            kind=body.kind, titles=tuple(titles), year=body.year, season=body.season, episode=body.episode,
            media_category=body.media_category, categories=tuple(body.categories),
            protocols=frozenset(body.protocols) if body.protocols else None, imdb_id=body.imdb_id,
            tmdb_id=body.tmdb_id, tvdb_id=body.tvdb_id, anidb_id=body.anidb_id, tvmaze_id=body.tvmaze_id,
            limit=body.limit, origin="herstel" if recovery else "diagnose"))
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    indexers = sources.load_indexers()
    scores, weights, cfg = sources.load_scores(req.media_category)
    check = sources.graph_check(req)
    max_sources = int(sr.get("orchestrator.max_sources"))
    if body.dry_run:
        plan = planner.plan(profiles.get(key), req, indexers, scores, weights,
                            breakers=ORCHESTRATOR.breakers.snapshot(),
                            usage=ORCHESTRATOR.limiter.usage()["sources"], max_sources=max_sources, target_check=check)
        return {"profile": key, "dry_run": True, "plan": plan.as_dict()}
    ORCHESTRATOR.max_sources = max_sources
    try:
        outcome = ORCHESTRATOR.search(key, req, indexers, scores, weights, target_check=check, trial_cfg=cfg,
                                      me=origin.self_node(), max_hops=origin.max_hops())
    except chain.Refused as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": exc.message}) from None
    audit(principal.actor, "search_orchestrator.trial_search",
          f"Zoekproef met profiel {key}: {len(outcome.items)} resultaten uit {outcome.budget['requests']['used']} "
          "verzoeken", detail={"profile": key, "kind": req.kind, "cached": outcome.cached,
                               "sources": {s.source_id: s.status for s in outcome.sources}})
    return {"dry_run": False, **outcome.as_dict()}


def _default_profile() -> str:
    return str(sr.get("orchestrator.default_profile"))
