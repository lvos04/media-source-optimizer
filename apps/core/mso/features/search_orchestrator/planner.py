"""Planning (architectuur §7.2): kandidaten → uitsluiten → rangschikken op de doelgroepscore van S5 met de nadruk
van het profiel → kiezen in ronden binnen het zoekbudget. Zuiver: alle toestand komt als argument binnen."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mso.features.indexer_engine.contract import SearchQuery as EngineQuery
from mso.features.scoring import dimensions as D
from mso.features.scoring import trial
from mso.features.search_orchestrator import chain, matching
from mso.features.search_orchestrator.models import Indexer, SearchRequest, SourceOutcome, SourceScore
from mso.features.search_orchestrator.profiles import Profile

MAX_SOURCES = 16  # bronnen per zoekvraag groeien niet mee met het aantal indexers (architectuur §15.1)
FIRST, EXPLORE, FALLBACK, OTHER_PROTOCOL = "eerste_keus", "verkenning", "terugval", "ander_protocol"


@dataclass
class Planned:
    indexer: Indexer
    query: EngineQuery
    basis: str
    round: str
    priority: float | None


@dataclass
class Plan:
    rounds: list[tuple[str, list[Planned]]] = field(default_factory=list)
    skipped: list[SourceOutcome] = field(default_factory=list)
    not_selected: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"rounds": [{"round": name, "sources": [{"source_id": p.indexer.source_id, "label": p.indexer.label,
                                                        "priority": p.priority, "match_basis": p.basis,
                                                        "spared": p.indexer.spared,
                                                        "autopilot_priority": p.indexer.autopilot_priority}
                                                       for p in items]} for name, items in self.rounds],
                "skipped": [s.as_dict() for s in self.skipped], "not_selected": self.not_selected}


def priority(profile: Profile, score: SourceScore | None, weights: Mapping[str, float]) -> float | None:
    """Dynamische prioriteit: het gewogen meetkundig gemiddelde van S5, met de gewichten van het profiel erover.
    Zonder gemeten prestaties is er geen prioriteit (achteraan, nooit als 0)."""
    if score is None or score.score is None:
        return None
    adjusted = {k: weights.get(k, 0.0) * profile.emphasis.get(k, 1.0) for k in score.dims}
    return D.total([{"key": k, "measured": True, "lower": v} for k, v in score.dims.items()], adjusted)


def _exclusion(profile: Profile, req: SearchRequest, ix: Indexer, breakers: Mapping[str, Mapping[str, Any]],
               usage: Mapping[str, Mapping[str, Any]], target_check: Callable[[str], str] | None) -> tuple[str, str]:
    if not ix.enabled or ix.owner_excluded:
        return "skipped_scope", "Uitgezet (eigen keuze van de eigenaar)"
    if ix.unusable:
        return "skipped_scope", ix.unusable
    refusal = chain.target_refusal(req, ix.source_id) or (target_check(ix.source_id) if target_check else "")
    if refusal:
        return "skipped_cycle", refusal
    scope = "anime" if (req.media_category or "").endswith("-anime") else "normal"
    if req.media_category and scope not in ix.scopes:
        return "skipped_scope", f"Bron is niet bedoeld voor {scope}"
    br = breakers.get(ix.source_id)
    if br and br["state"] == "open" and (br["waits_for_owner"] or (br["open_for_s"] or 0) > 0):
        wait = "wacht op jou" if br["waits_for_owner"] else f"nog {round(br['open_for_s'])} s"
        return "breaker_open", f"Stroomonderbreker open ({br['reason']}; {wait})"
    used = usage.get(ix.source_id, {})
    if used.get("blocked_s", 0) > 0:
        return "rate_limited", f"De bron vroeg om te wachten (nog {round(used['blocked_s'])} s)"
    quota, today = ix.limits.daily_quota, int(used.get("today", 0))
    if quota and today >= quota:
        return "quota_exhausted", "Dagquotum van de bron is op"
    if quota and profile.quota_reserve and quota - today <= quota * profile.quota_reserve:
        return "backoff", (f"Quotumreserve: dit profiel laat {round(profile.quota_reserve * 100)} % van het "
                           "dagquotum staan voor ander verkeer")
    return "", ""


def plan(profile: Profile, req: SearchRequest, indexers: list[Indexer], scores: Mapping[str, SourceScore],
         weights: Mapping[str, float], *, breakers: Mapping[str, Mapping[str, Any]] | None = None,
         usage: Mapping[str, Mapping[str, Any]] | None = None, max_sources: int = MAX_SOURCES,
         trial_budget: int = 0, target_check: Callable[[str], str] | None = None) -> Plan:
    out = Plan()
    ranked: list[tuple[tuple[Any, ...], Indexer, float | None]] = []
    for ix in indexers:
        sc = scores.get(ix.source_id)
        prio = priority(profile, sc, weights)
        # Autopilot (``search_hints``): een ontziene bron achteraan, daarna de vastgelegde zoekvolgorde, dan de score
        ranked.append(((ix.spared, not (sc and sc.pinned), ix.autopilot_priority is None, ix.autopilot_priority or 0,
                        prio is None, -(prio or 0.0), ix.source_id), ix, prio))
    ranked.sort(key=lambda t: t[0])

    own: list[Planned] = []
    other: list[Planned] = []
    trials: list[Planned] = []
    upstreams: dict[str, str] = {}
    for _, ix, prio in ranked:
        def skip(status: str, message: str, ix: Indexer = ix, prio: float | None = prio) -> None:
            out.skipped.append(SourceOutcome(ix.source_id, ix.label, status, message=message, priority=prio))

        status, message = _exclusion(profile, req, ix, breakers or {}, usage or {}, target_check)
        if status:
            skip(status, message)
            continue
        wrong_protocol = req.protocols is not None and ix.protocol not in req.protocols
        if wrong_protocol and not (profile.cross_protocol and req.allow_cross_protocol):
            skip("skipped_scope", f"Protocol {ix.protocol} is niet gevraagd")
            continue
        built = matching.query_for(req, ix)
        if built is None:
            skip("skipped_scope", "De bron ondersteunt geen van de gevraagde id's en er is geen titel om op te zoeken")
            continue
        if ix.upstream and ix.upstream in upstreams:  # hooguit één verzoek per bovenstroomse bron per zoekvraag
            skip("skipped_cycle", f"Zelfde bovenstroomse bron als {upstreams[ix.upstream]}")
            continue
        if ix.upstream:
            upstreams[ix.upstream] = ix.source_id
        item = Planned(ix, built[0], built[1], FIRST, prio)
        sc = scores.get(ix.source_id)
        (other if wrong_protocol else trials if sc and sc.in_trial else own).append(item)

    # gratis eerst; zonder gratis bronnen is de gewone rangorde de eerste keus
    first = ([p for p in own if p.indexer.free] if profile.free_first else [])[:profile.top_k] or own[:profile.top_k]
    rest = [p for p in own if p not in first]
    explore: list[Planned] = []
    pool = {p.indexer.source_id: p for p in trials}
    for _ in range(min(profile.exploration, trial_budget)):
        cands = [{"source_id": sid, "estimate": scores[sid].estimate, "lower": scores[sid].lower} for sid in pool]
        picked = trial.pick(cands)  # de proefbron met het breedste interval: meeste te leren
        if picked is None:
            break
        explore.append(pool.pop(picked))

    room = min(max_sources, profile.max_requests)
    for name, items in ((FIRST, first), (EXPLORE, explore), (FALLBACK, rest[:profile.fallback_k]),
                        (OTHER_PROTOCOL, other[:profile.fallback_k])):
        chosen = items[:room]
        room -= len(chosen)
        for p in chosen:
            p.round = name
        if chosen:
            if name == EXPLORE and out.rounds and out.rounds[-1][0] == FIRST:
                out.rounds[-1][1].extend(chosen)  # verkenning loopt mee in de eerste ronde
            else:
                out.rounds.append((name, chosen))
    selected = {p.indexer.source_id for _, items in out.rounds for p in items}
    out.not_selected = [p.indexer.source_id for p in (*own, *trials, *other) if p.indexer.source_id not in selected]
    return out
