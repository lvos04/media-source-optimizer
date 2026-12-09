"""Uitvoering van een zoekvraag: kringcontrole → cache → planning → ronden binnen het zoekbudget → koppelen op id,
ontdubbelen en rangschikken, met per bron een uitslag in een vaste foutklasse.

Een defecte, trage of uitgeputte bron houdt de zoekvraag nooit tegen: elk verzoek loopt in een eigen draad met een
grens per indexer, de zoekvraag stopt uiterlijk op het tijdbudget van het profiel en er wordt niet herhaald (herhalen
gebeurt op geen enkele laag binnen één zoekvraag; de stroomonderbreker van S1 regelt het terugkomen).
"""

from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.breaker import BREAKERS, Breakers
from mso.features.indexer_engine.contract import EngineRelease
from mso.features.indexer_engine.errors import EngineError, classify
from mso.features.indexer_engine.ratelimit import LIMITER, IndexerLimiter
from mso.features.scoring import trial
from mso.features.scoring.settings import DEFAULT_WEIGHTS
from mso.features.search_orchestrator import chain, matching, planner, profiles
from mso.features.search_orchestrator.cache import QueryCache
from mso.features.search_orchestrator.concurrency import AdaptiveLimit
from mso.features.search_orchestrator.models import Indexer, Outcome, SearchRequest, SourceOutcome, SourceScore
from mso.features.search_orchestrator.planner import Planned

MAX_PER_SOURCE = 500  # resultaten per bron die worden verwerkt; de rest telt niet mee


def _host(p: Planned) -> str:
    """Host uit ``Indexer.upstream`` (``host:poort/pad``); leeg = onbekend, dan beslist alleen de limiter.

    shortcut: een IPv6-adres levert hier geen host op en valt terug op de limiter, tot ``Indexer`` zijn host draagt.
    """
    return p.indexer.upstream.split(":", 1)[0]


class _Run:
    """Toestand van één zoekvraag."""

    def __init__(self, profile: profiles.Profile, req: SearchRequest, deadline: float,
                 suitable: Callable[[NormalizedRelease], bool] | None) -> None:
        self.profile, self.req, self.deadline, self.suitable = profile, req, deadline, suitable
        self.requests = 0
        self.results: list[NormalizedRelease] = []
        self.suitable_keys: set[str] = set()
        self.starved = False

    def add(self, accepted: list[NormalizedRelease]) -> None:
        self.results.extend(accepted)
        for r in accepted:
            if self.suitable is None or self.suitable(r):
                strong, weak = matching.identity(r)
                self.suitable_keys.add(strong or weak or r.release_key)

    def enough(self, n: int) -> bool:
        return n > 0 and len(self.suitable_keys) >= n


class Orchestrator:
    def __init__(self, *, breakers: Breakers = BREAKERS, limiter: IndexerLimiter = LIMITER,
                 limit: AdaptiveLimit | None = None, cache: QueryCache | None = None,
                 clock: Callable[[], float] = time.monotonic, max_sources: int = planner.MAX_SOURCES) -> None:
        self.breakers, self.limiter, self._clock, self.max_sources = breakers, limiter, clock, max_sources
        self.limit = limit or AdaptiveLimit()
        self.cache = cache or QueryCache()
        self.inflight = chain.InFlight()
        self._pool = ThreadPoolExecutor(max_workers=self.limit.maximum, thread_name_prefix="mso-zoek")
        self._lock = threading.Lock()
        self._day: date | None = None
        self._today: dict[str, int] = defaultdict(int)
        self._per_profile: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    # ------------------------------------------------------------------ ingang
    def search(self, profile_key: str, req: SearchRequest, indexers: list[Indexer],
               scores: Mapping[str, SourceScore] | None = None, weights: Mapping[str, float] | None = None, *,
               suitable: Callable[[NormalizedRelease], bool] | None = None,
               target_check: Callable[[str], str] | None = None, trial_cfg: Mapping[str, Any] | None = None,
               me: str = "mso", max_hops: int = chain.MAX_HOPS) -> Outcome:
        """Voer één zoekvraag uit. ``suitable`` is het oordeel van de vrager (bijv. de kwaliteitspoort van
        MediaGuard via de Recovery Engine) en bepaalt alleen of er verder gezocht wordt, nooit wat er gebeurt met
        een resultaat. Gooit ``chain.Refused`` bij een kring en ``ValueError``/``KeyError`` bij een ongeldige vraag."""
        profile = profiles.get(profile_key)
        req = matching.clean_request(req)
        try:
            chain.admit(req, profile.key, me=me, max_hops=max_hops)
            with self.inflight.enter(req, profile.key):
                return self._cached(profile, req, indexers, scores or {}, weights or DEFAULT_WEIGHTS, suitable,
                                    target_check, trial_cfg)
        except chain.Refused:
            self._count(profile.key, "refused")
            raise

    def _cached(self, profile: profiles.Profile, req: SearchRequest, *args: Any) -> Outcome:
        suitable = args[3]
        if profile.cache_ttl_s <= 0 or suitable is not None:  # een eigen oordeel hoort bij één vrager
            return self._execute(profile, req, *args)
        # de inrichting hoort bij de sleutel: een uitgezette of gewijzigde indexer levert nooit een oud antwoord
        setup = ",".join(sorted(f"{i.source_id}:{int(i.enabled)}:{i.upstream}:{'+'.join(i.scopes)}" for i in args[0]))
        key = "|".join((profile.key, str(req.origin == "feed"), ",".join(sorted(req.visited)), req.fingerprint(),
                        setup))
        deadline, leading = self._clock() + profile.time_budget_s, False
        while not leading:
            hit = self.cache.get(key)
            if hit is not None:
                self._count(profile.key, "cached")
                return replace(deepcopy(hit), cached=True)
            running = self.cache.lead(key)
            if running is None:
                leading = True
            elif not running.wait(max(0.0, deadline - self._clock())):
                break  # de eerste vrager is te traag: zelf zoeken, zonder de cache te vullen
        try:
            outcome = self._execute(profile, req, *args)
            if leading and any(s.status in ("ok", "empty") for s in outcome.sources):
                self.cache.put(key, deepcopy(outcome), profile.cache_ttl_s)
            return outcome
        finally:
            if leading:
                self.cache.done(key)

    # ------------------------------------------------------------------ uitvoering
    def _execute(self, profile: profiles.Profile, req: SearchRequest, indexers: list[Indexer],
                 scores: Mapping[str, SourceScore], weights: Mapping[str, float],
                 suitable: Callable[[NormalizedRelease], bool] | None,
                 target_check: Callable[[str], str] | None, trial_cfg: Mapping[str, Any] | None) -> Outcome:
        start = self._clock()
        with self._lock:
            self._roll_day()
            budget = trial.budget(self._today["searches"], self._today["trial"], dict(trial_cfg)) if trial_cfg else 0
        plan = planner.plan(profile, req, indexers, scores, weights, breakers=self.breakers.snapshot(),
                            usage=self.limiter.usage()["sources"], max_sources=self.max_sources,
                            trial_budget=budget, target_check=target_check)
        run = _Run(profile, req, start + profile.time_budget_s, suitable)
        reports, rounds, not_selected = list(plan.skipped), [], list(plan.not_selected)
        for name, items in plan.rounds:
            if rounds and run.enough(profile.min_results):
                not_selected.extend(p.indexer.source_id for p in items)  # genoeg: geen terugval nodig
                continue
            rounds.append(name)
            self._run_round(items, run, reports)

        order = {p.indexer.source_id: i for i, p in enumerate(p for _, ps in plan.rounds for p in ps)}
        items = matching.dedupe(sorted(run.results, key=lambda r: order.get(r.source_id, len(order))))
        quality = profile.key == "beste_kwaliteit"
        items.sort(key=lambda r: (-(r.parsed.resolution or 0) if quality else 0, -r.confidence))
        explored = sum(1 for s in reports if s.round == planner.EXPLORE and s.status not in ("not_started", "backoff"))
        with self._lock:
            self._today["searches"] += 1
            self._today["requests"] += run.requests
            self._today["trial"] += explored
        self._count(profile.key, "searches")
        self._count(profile.key, "requests", run.requests)
        return Outcome(
            profile=profile.key, items=items[:req.limit], sources=reports, rounds=rounds,
            sufficient=run.enough(profile.min_results), suitable=len(run.suitable_keys),
            fallback_used=len(rounds) > 1, not_selected=not_selected,
            budget={"time_s": {"used": round(self._clock() - start, 3), "limit": profile.time_budget_s},
                    "requests": {"used": run.requests, "limit": profile.max_requests}})

    def _run_round(self, items: list[Planned], run: _Run, reports: list[SourceOutcome]) -> None:
        profile = run.profile
        pending: deque[Planned] = deque(items)
        running: dict[Future[Any], tuple[Planned, float, float]] = {}

        def report(p: Planned, status: str, message: str, started: float | None = None) -> None:
            latency = None if started is None else round((self._clock() - started) * 1000)
            reports.append(SourceOutcome(p.indexer.source_id, p.indexer.label, status, latency_ms=latency,
                                         message=message, round=p.round, priority=p.priority, match_basis=p.basis))

        while pending or running:
            now = self._clock()
            if now >= run.deadline or run.enough(profile.stop_after):
                break
            while pending and len(running) < profile.fanout and run.requests < profile.max_requests:
                # de limiter van S1 weigert een verzoek boven de grens per host meteen: zo'n bron wacht hier op een
                # vrije plek bij zijn host in plaats van 'backoff' te krijgen (meer indexers achter één adres)
                busy = Counter(_host(q) for q, _, _ in running.values())
                p = next((q for q in pending if not _host(q) or busy[_host(q)] < q.indexer.limits.per_host), None)
                if p is None:
                    break
                if not self.limit.acquire(0.0 if running else min(0.25, run.deadline - now)):
                    run.starved = True
                    break
                pending.remove(p)
                run.requests += 1
                started = self._clock()
                due = started + min(profile.source_timeout_s, p.indexer.timeout_s or profile.source_timeout_s)
                running[self._pool.submit(self._call, p)] = (p, started, due)
            if not running:
                if not pending or run.requests >= profile.max_requests:
                    break
                time.sleep(0.01)  # geen plek en de wachtrij is vol: niet rondtollen tot het tijdbudget op is
                continue
            horizon = min(run.deadline, *(due for _, _, due in running.values()))
            done, _ = wait(running, timeout=max(0.0, horizon - self._clock()), return_when=FIRST_COMPLETED)
            for f in done:
                p, started, _ = running.pop(f)
                self._finish(p, f, started, run, reports)
            now = self._clock()
            for f, (p, started, due) in list(running.items()):
                if now >= due and not f.done():  # grens per indexer: de zoekvraag gaat verder zonder deze bron
                    del running[f]
                    self.limit.note(True)
                    if not p.indexer.via_engine:
                        self.breakers.record(p.indexer.source_id, "timeout")
                    report(p, "timeout", "Geen antwoord binnen de grens per indexer", started)

        stopped = run.enough(profile.stop_after)
        for p, started, _ in running.values():
            if stopped:
                report(p, "not_awaited", "Genoeg resultaten: het antwoord is niet afgewacht", started)
            else:
                self.limit.note(True)
                report(p, "timeout", "Het tijdbudget van het profiel is op", started)
        for p in pending:
            if stopped:
                report(p, "not_started", "Genoeg resultaten: niet meer bevraagd")
            elif run.requests >= profile.max_requests:
                report(p, "not_started", "Het zoekbudget (aantal verzoeken) van het profiel is op")
            elif run.starved:
                report(p, "backoff", "Te veel gelijktijdige zoekverzoeken; geen plek binnen het tijdbudget")
            else:
                report(p, "not_started", "Het tijdbudget van het profiel is op")

    def _call(self, p: Planned) -> list[NormalizedRelease]:
        try:
            with self.inflight.inside():
                if not p.indexer.via_engine:
                    self.breakers.check(p.indexer.source_id)
                return p.indexer.run(p.query)
        finally:
            self.limit.release()

    def _finish(self, p: Planned, f: Future[Any], started: float, run: _Run, reports: list[SourceOutcome]) -> None:
        ix, latency = p.indexer, round((self._clock() - started) * 1000)
        out = SourceOutcome(ix.source_id, ix.label, "ok", latency_ms=latency, round=p.round, priority=p.priority,
                            match_basis=p.basis)
        reports.append(out)
        try:
            raw = f.result()
            if not isinstance(raw, list):
                raise EngineError("parse_error", "De bron gaf geen lijst met resultaten")
        except Exception as exc:  # een bron mag de zoekvraag nooit laten vallen
            err = exc.error if isinstance(exc, EngineError) else classify(exc)
            if not getattr(exc, "recorded", False) and err.status != "breaker_open":
                self.breakers.record(ix.source_id, err.status, err.retry_after_s)
            self.limit.note(err.status == "timeout")
            out.status, out.message = err.status, err.message
            return
        self.limit.note(False)
        if not ix.via_engine:
            self.breakers.record(ix.source_id, "ok" if raw else "empty")
        accepted = []
        for r in raw[:MAX_PER_SOURCE]:
            n = matching.normalise(r, ix, run.req)
            reason, basis = ("onbruikbaar", p.basis) if n is None else matching.verify(n, run.req, p.basis)
            if n is None or reason:
                out.rejected += 1
                continue
            n.confidence = round(n.confidence * matching.CONFIDENCE[basis], 4)
            n.extra["match_basis"] = basis
            if isinstance(n, EngineRelease):
                n.match_basis = basis
            accepted.append(n)
        out.count = len(accepted)
        if not accepted:
            out.status = "empty"
            if out.rejected:
                out.message = f"{out.rejected} resultaten verworpen bij de koppeling op id of titel"
        run.add(accepted)

    # ------------------------------------------------------------------ tellers en status
    def _roll_day(self) -> None:
        today = datetime.now(UTC).date()
        if self._day != today:
            self._day = today
            self._today.clear()

    def _count(self, profile_key: str, what: str, n: int = 1) -> None:
        with self._lock:
            self._per_profile[profile_key][what] += n

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._roll_day()
            today = {k: self._today[k] for k in ("searches", "requests", "trial")}
            per_profile = {k: dict(v) for k, v in sorted(self._per_profile.items())}
        return {"concurrency": self.limit.snapshot(), "cache": self.cache.stats(),
                "budget": {"today": today, "per_profile": per_profile, "max_sources_per_search": self.max_sources,
                           "profiles": {p.key: {"time_budget_s": p.time_budget_s, "max_requests": p.max_requests,
                                                "source_timeout_s": p.source_timeout_s,
                                                "quota_reserve": p.quota_reserve} for p in profiles.PROFILES.values()}},
                "recovery_running": self.inflight.recovery_running()}


ORCHESTRATOR = Orchestrator()
