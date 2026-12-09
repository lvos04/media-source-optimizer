"""Search aggregator: fan-out over Prowlarr, direct indexers/Spotweb and pluggable backends with per-source
timeouts and an honest per-source status report, then normalise, classify (4 MediaGuard categories, anime kept
apart via source scopes), language-filter, flag likely false positives, dedupe by protocol identity (never by
title) and paginate.

Fake releases (a program or a double extension like ``.mkv.exe`` in the name — :mod:`mso.domain.releasegate`) get
the flag ``uitvoerbaar`` and rank last in every sort order; MSO's own Newznab/Torznab feed leaves them out entirely,
so Sonarr/Radarr behind it never grab them.

Contract (AGENT_BRIEF): ``search(query, *, trace=None, actor='system') -> SearchResult``.
"""

from __future__ import annotations

import logging
import math
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mso.connectors import base as cb
from mso.db import get_db, jsonb
from mso.domain import categories as C
from mso.domain import outcomes, releasegate
from mso.domain.release import NormalizedRelease, dedupe, is_episodic, query_year, title_similarity
from mso.features.search import origin
from mso.features.search import settings as S
from mso.features.search.backends import BACKENDS
from mso.features.search.models import SearchQuery, SearchResult, SourceError, SourceReport
from mso.features.search.urls import (
    MAX_NZB_BYTES,
    MAX_TORRENT_BYTES,
    Fetched,
    fill_secret,
    public_link,
    redact_magnet,
    safe_fetch,
    strip_secret,
)
from mso.security import redact
from mso.vault import get_vault

__all__ = [
    "SearchQuery",
    "SearchResult",
    "SourceReport",
    "search",
    "fetch_download",
    "get_cached",
    "item_view",
    "is_blacklisted",
]
LOGGER = logging.getLogger(__name__)
QUERIED_STATUSES = {"ok", "empty", "timeout", "error", "category_error", "auth_error"}
MISMATCH_FLAGS = {
    "seizoen_wijkt_af",
    "aflevering_wijkt_af",
    "absolute_wijkt_af",
    "imdb_wijkt_af",
    "tvdb_wijkt_af",
    "tmdb_wijkt_af",
    "jaar_wijkt_af",
    "titel_wijkt_af",
    "aflevering_geen_film",
    "nummering_ontbreekt",
}
ENGINE_TASK = "engine"  # same value as native.ENGINE_TASK (imported lazily: registry imports this module)
PROWLARR_FAILURE_SLACK_S = 5  # Prowlarr's mostRecentFailure may be stamped slightly before our request
PROWLARR_PARALLEL = 2  # Prowlarr keeps working on a search after we gave up: never pile up more than this
_PROWLARR_SLOTS = threading.BoundedSemaphore(PROWLARR_PARALLEL)


class SearchBusy(Exception):
    """The user already has the maximum number of (different) searches running."""


@dataclass
class _Flight:
    """An in-flight search that identical requests wait for instead of starting their own (coalescing)."""

    done: threading.Event = field(default_factory=threading.Event)
    result: SearchResult | None = None
    error: BaseException | None = None


_FLIGHTS: dict[str, _Flight] = {}
_ACTIVE_BY_ACTOR: dict[str, int] = {}
_FLIGHT_LOCK = threading.Lock()


@dataclass
class _Timing:
    """Time budget of one search. ``prowlarr_first`` = Prowlarr's first attempt; one automatic retry with a longer
    time-out happens only when the remaining budget allows a strictly longer attempt."""

    timeout: float
    prowlarr_first: float
    prowlarr_retry: float
    budget: float
    auto_retry: bool
    started: float = field(default_factory=time.monotonic)

    def remaining(self) -> float:
        return self.budget - (time.monotonic() - self.started)


def timing(*, slow: bool = False) -> _Timing:
    timeout = float(S.get("search.timeout_s", 15))
    retry = max(timeout, float(S.get("search.prowlarr_retry_timeout_s", 45)))
    budget = max(timeout, float(S.get("search.time_budget_s", 35)))
    if slow:  # user asked "opnieuw proberen" after a slow Prowlarr: one long attempt, no extra retry
        return _Timing(timeout, retry, retry, max(budget, retry + 2), auto_retry=False)
    return _Timing(timeout, timeout, retry, budget, auto_retry=bool(S.get("search.prowlarr_auto_retry", True)))


@dataclass
class _Task:
    source_id: str
    label: str
    scopes: tuple[str, ...]
    run: Any  # () -> list[NormalizedRelease]
    target: str = ""
    detail: dict[str, Any] = field(default_factory=dict)  # per-task extras (Prowlarr: per-indexer data)


def is_blacklisted(release_key: str) -> bool:
    """Slice D's blacklist when installed; absent module → nothing is blacklisted."""
    try:
        from mso.features.recovery import blacklist  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        return bool(blacklist.is_blacklisted(release_key))
    except Exception:
        LOGGER.warning("blacklist-controle mislukt voor %s", release_key)
        return False


def _source_rows() -> dict[str, dict[str, Any]]:
    return {
        r["id"]: r
        for r in get_db().fetchall(
            "SELECT id, kind, label, origin, scopes, private, enabled, reliability, meta FROM sources"
        )
    }


def _protocol_ok(query: SearchQuery, protocol: str) -> bool:
    return not query.protocols or protocol in query.protocols


def _scope_ok(query: SearchQuery, scopes: tuple[str, ...] | list[str]) -> bool:
    return not query.media_category or C.scope_allows(list(scopes), query.media_category)


# ------------------------------------------------------------------ planning
def _plan(
    query: SearchQuery,
    trace: origin.Trace,
    allowed_kinds: set[str] | None,
    tm: _Timing | None = None,
    *,
    feed: bool = False,
    media_ref: str | None = None,
    suitable: Callable[[NormalizedRelease], bool] | None = None,
) -> tuple[list[_Task], list[SourceReport]]:
    from mso.features.indexers import registry
    from mso.features.search import native

    g = origin.build_graph()
    sources = _source_rows()
    tasks: list[_Task] = []
    skipped: list[SourceReport] = []
    tm = tm or timing()
    timeout = tm.timeout
    per_source = int(S.get("search.per_source_limit", 100))

    # Prowlarr hub
    if (
        cb.is_configured("prowlarr")
        and S.get("search.prowlarr_enabled", True)
        and (allowed_kinds is None or "prowlarr" in allowed_kinds)
    ):
        dec = origin.check_target(g, trace, "prowlarr")
        if not dec.allowed:
            skipped.append(
                SourceReport("prowlarr", "Prowlarr", "skipped_cycle", message=f"{dec.reason}: {dec.message}")
            )
        else:
            from mso.features.indexers.prowlarr_sync import mso_indexer_ids

            allowed, excluded = origin.hub_children(g, trace, "prowlarr")
            mso_ids = mso_indexer_ids()
            for child, why in excluded:
                skipped.append(
                    SourceReport(
                        child,
                        (sources.get(child) or {}).get("label") or child,
                        "skipped_cycle",
                        message=f"cycle_detected: {why}",
                        parent="prowlarr",
                    )
                )
            skip_failing = bool(S.get("search.prowlarr_skip_failing", True))
            skip_irrelevant = bool(S.get("search.prowlarr_skip_irrelevant", True))
            ids: list[int] = []
            labels: dict[int, str] = {}
            counts = {"scope": 0, "broken": 0, "irrelevant": 0}
            for child in allowed:
                src = sources.get(child)
                if not src or not src["enabled"]:
                    continue
                meta = src.get("meta") or {}
                cid = int(child.split(":", 1)[1])
                if cid in mso_ids:
                    skipped.append(
                        SourceReport(
                            child,
                            src["label"],
                            "skipped_cycle",
                            message="cycle_detected: MSO-registratie in Prowlarr",
                            parent="prowlarr",
                        )
                    )
                    continue
                proto = "torrent" if src["kind"] == "torrent_indexer" else "usenet"
                if not _protocol_ok(query, proto):
                    continue
                if skip_irrelevant and meta.get("library_relevant") is False:
                    counts["irrelevant"] += 1
                    skipped.append(
                        SourceReport(
                            child,
                            src["label"],
                            "skipped_scope",
                            message="Niet relevant voor bibliotheek: "
                            + (meta.get("relevance_reason") or "geen series-/filmcategorieën"),
                            parent="prowlarr",
                        )
                    )
                    continue
                if skip_failing and meta.get("prowlarr_broken"):
                    counts["broken"] += 1
                    msgs = [i.get("message", "") for i in meta.get("prowlarr_health") or [] if i.get("broken")]
                    skipped.append(
                        SourceReport(
                            child,
                            src["label"],
                            "unavailable",
                            message="Werkt niet volgens Prowlarr: " + ("; ".join(msgs)[:300] or "storing"),
                            parent="prowlarr",
                        )
                    )
                    continue
                if not _scope_ok(query, src["scopes"]):
                    counts["scope"] += 1
                    skipped.append(
                        SourceReport(
                            child,
                            src["label"],
                            "skipped_scope",
                            message=f"Bereik {' + '.join(src['scopes'])} past niet bij {query.media_category}",
                            parent="prowlarr",
                        )
                    )
                    continue
                ids.append(cid)
                labels[cid] = src["label"]
            known_children = any(s.startswith("prowlarr:") for s in sources)
            extra = []
            if counts["scope"]:
                extra.append(f"{counts['scope']} buiten bereik ({C.scope_for(query.media_category or 'tv')})")
            if counts["broken"]:
                extra.append(f"{counts['broken']} werken niet volgens Prowlarr")
            if counts["irrelevant"]:
                extra.append(f"{counts['irrelevant']} niet relevant voor bibliotheek")
            if known_children and not ids:
                skipped.append(
                    SourceReport(
                        "prowlarr",
                        "Prowlarr",
                        "skipped_scope",
                        message="Geen Prowlarr-indexer met passend bereik/protocol"
                        + (f" ({'; '.join(extra)})" if extra else ""),
                    )
                )
            else:
                privates = {
                    int(s.split(":")[1])
                    for s, r in sources.items()
                    if s.startswith("prowlarr:") and r["private"]
                }
                note = (
                    f"{len(ids)} indexers" if known_children else "alle indexers (nog niet gesynchroniseerd)"
                )
                if extra:
                    note += "; " + "; ".join(extra)
                detail: dict[str, Any] = {"ids": ids if known_children else None, "labels": labels}

                def run_prowlarr(
                    ids: list[int] | None = ids if known_children else None,
                    privates: set[int] = privates,
                    mso_ids: set[int] = mso_ids,
                    detail: dict[str, Any] = detail,
                ) -> list[NormalizedRelease]:
                    return _prowlarr_with_retry(
                        query, trace, ids, privates, mso_ids, tm, per_source, detail=detail
                    )

                tasks.append(
                    _Task(
                        "prowlarr",
                        f"Prowlarr ({note})",
                        ("normal", "anime"),
                        run_prowlarr,
                        target="prowlarr",
                        detail=detail,
                    )
                )

    # direct indexers + spotweb: via the native engine (own adapter, or search.native_engine) or the direct client
    engine_rows: list[dict[str, Any]] = []
    for row in registry.list_rows(enabled_only=True):
        sid = registry.source_id(row)
        kind = "spotweb" if row["kind"] == "spotweb" else "direct"
        if allowed_kinds is not None and kind not in allowed_kinds:
            continue
        if not _protocol_ok(query, registry.protocol_of(row)):
            continue
        if native.uses_engine(row):
            if not native.searched(row):
                continue
            if not native.is_listing(query):
                engine_rows.append(row)  # scope, cycle, breaker and quota: decided per source by the orchestrator
                continue
        if not _scope_ok(query, row["scopes"]):
            skipped.append(
                SourceReport(
                    sid,
                    row["label"],
                    "skipped_scope",
                    message=f"Bereik {', '.join(row['scopes'])} past niet bij {query.media_category}",
                )
            )
            continue
        dec = origin.check_target(g, trace, sid)
        if not dec.allowed:
            skipped.append(
                SourceReport(sid, row["label"], "skipped_cycle", message=f"{dec.reason}: {dec.message}")
            )
            continue

        def run_direct(row: dict[str, Any] = row) -> list[NormalizedRelease]:
            if native.uses_engine(row):  # text-less query: the latest releases through adapter.rss
                return native.listing(row, query, per_source)
            return registry.search(row, query, trace_header=trace.header(), limit=per_source, timeout=timeout)

        tasks.append(_Task(sid, row["label"], tuple(row["scopes"]), run_direct, target=sid))
    if engine_rows:
        engine_detail: dict[str, Any] = {"engine": True}

        def run_engine() -> list[NormalizedRelease]:
            outcome = native.search(
                query, trace, engine_rows, feed=feed, limit=per_source, media_ref=media_ref, suitable=suitable
            )
            engine_detail["outcome"] = outcome
            return outcome.items

        tasks.append(
            _Task(
                native.ENGINE_TASK,
                f"Eigen indexers ({len(engine_rows)})",
                ("normal", "anime"),
                run_engine,
                target=native.ENGINE_TASK,
                detail=engine_detail,
            )
        )

    # pluggable backends (e.g. Slice B header index)
    for b in list(BACKENDS.values()):
        if allowed_kinds is not None and b.kind not in allowed_kinds:
            continue
        if query.protocols and not (b.protocols & query.protocols):
            continue
        if not _scope_ok(query, b.scopes):
            skipped.append(SourceReport(b.source_id, b.label, "skipped_scope"))
            continue
        dec = origin.check_target(g, trace, b.source_id)
        if not dec.allowed:
            skipped.append(
                SourceReport(b.source_id, b.label, "skipped_cycle", message=f"{dec.reason}: {dec.message}")
            )
            continue
        tasks.append(_Task(b.source_id, b.label, b.scopes, lambda b=b: b.fn(query), target=b.source_id))
    return tasks, skipped


def _prowlarr_with_retry(
    query: SearchQuery,
    trace: origin.Trace,
    ids: list[int] | None,
    privates: set[int],
    mso_ids: set[int],
    tm: _Timing,
    limit: int,
    *,
    detail: dict[str, Any],
) -> list[NormalizedRelease]:
    """At most ``PROWLARR_PARALLEL`` Prowlarr searches at once (a timed-out search keeps Prowlarr busy, so
    firing more only makes every later search slower), then one attempt plus — when Prowlarr timed out and the
    time budget allows a strictly longer attempt — one automatic retry with a longer time-out."""
    wait_s = max(0.5, tm.remaining() - 2)
    if not _PROWLARR_SLOTS.acquire(timeout=wait_s):
        detail["busy"] = True
        raise SourceError(
            "timeout",
            "Prowlarr is nog bezig met eerdere zoekopdrachten (die lopen in Prowlarr door na een time-out); "
            "probeer het zo opnieuw",
        )
    try:
        first = min(tm.prowlarr_first, max(2.0, tm.remaining() - 1))
        detail["timeouts"] = [round(first)]
        try:
            return _search_prowlarr(query, trace, ids, privates, mso_ids, first, limit, detail=detail)
        except SourceError as exc:
            longer = min(tm.prowlarr_retry, tm.remaining() - 1)
            if exc.status != "timeout" or not tm.auto_retry or longer <= first:
                raise
            detail["timeouts"].append(round(longer))
            detail["retried"] = True
            LOGGER.info("Prowlarr time-out na %.0f s; opnieuw met %.0f s", first, longer)
            return _search_prowlarr(query, trace, ids, privates, mso_ids, longer, limit, detail=detail)
    finally:
        _PROWLARR_SLOTS.release()


def _search_prowlarr(
    query: SearchQuery,
    trace: origin.Trace,
    ids: list[int] | None,
    privates: set[int],
    mso_ids: set[int],
    timeout: float,
    limit: int,
    *,
    detail: dict[str, Any] | None = None,
) -> list[NormalizedRelease]:
    from mso.connectors.prowlarr import ProwlarrClient, ProwlarrError, normalize_result, prowlarr_query

    cats = query.newznab_cats or (C.newznab_for(query.media_category) if query.media_category else None)
    started_at = datetime.now(UTC)
    t0 = time.monotonic()
    try:
        client = ProwlarrClient.from_config(timeout=timeout)
        with origin.outbound("prowlarr", query.fingerprint()):
            recs = client.search(
                query=prowlarr_query(
                    q=query.q,
                    season=query.season,
                    episode=query.episode
                    if query.episode is not None
                    else (
                        query.absolute_episode if query.kind == "tvsearch" and query.season is None else None
                    ),
                    imdb_id=query.imdb_id,
                    tvdb_id=query.tvdb_id,
                    tmdb_id=query.tmdb_id,
                ),
                type=query.kind,
                categories=cats,
                indexer_ids=ids,
                limit=limit,
                trace_header=trace.header(),
            )
    except ProwlarrError as exc:
        status = {
            "auth": "auth_error",
            "timeout": "timeout",
            "category": "category_error",
            "not_configured": "error",
        }.get(exc.code, "error")
        raise SourceError(status, exc.message) from exc
    out = []
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        try:
            if int(rec.get("indexerId") or -1) in mso_ids:
                continue  # never relay MSO's own results back (would be a loop artefact)
        except (TypeError, ValueError):
            pass
        r = normalize_result(rec, private_ids=privates)
        if _protocol_ok(query, r.protocol):
            out.append(r)
    if detail is not None:
        # Prowlarr's search response carries no per-indexer errors; its indexerstatus does (mostRecentFailure).
        # One cheap extra call, only with time to spare, so a slow search never gets slower.
        remaining = timeout - (time.monotonic() - t0)
        detail["failures"] = {}
        if remaining > 1.5:
            detail["failures"] = _prowlarr_failures(client, started_at, min(5.0, remaining - 0.5))
    return out


def _prowlarr_failures(client: Any, since: datetime, timeout: float) -> dict[int, str]:
    from mso.connectors.prowlarr import ProwlarrError

    try:
        rows = client.request("GET", "indexerstatus", timeout=timeout) or []
    except ProwlarrError:
        return {}
    out: dict[int, str] = {}
    cutoff = since - timedelta(seconds=PROWLARR_FAILURE_SLACK_S)
    for row in rows if isinstance(rows, list) else []:
        try:
            iid = int(row.get("indexerId"))
            failed = datetime.fromisoformat(str(row.get("mostRecentFailure")).replace("Z", "+00:00"))
        except (TypeError, ValueError, AttributeError):
            continue
        if failed.tzinfo is None:
            failed = failed.replace(tzinfo=UTC)
        if failed < cutoff:
            continue
        msg = "Prowlarr meldt een fout bij deze zoekopdracht"
        if row.get("disabledTill"):
            msg += f"; uitgeschakeld tot {str(row['disabledTill'])[:16].replace('T', ' ')} UTC"
        out[iid] = msg
    return out


# ------------------------------------------------------------------ post-processing
def _classify(r: NormalizedRelease, query: SearchQuery, scopes: list[str] | tuple[str, ...]) -> str | None:
    """Returns the media category or None when the result must be dropped (anime/normal kept apart)."""
    anime_evidence = C.TV_ANIME in set(r.categories) or (list(scopes) == ["anime"]) or r.parsed.anime_style
    is_movie = None
    if query.kind == "movie":
        is_movie = True
    elif query.kind == "tvsearch":
        is_movie = False
    mc = C.media_category_from(
        r.categories, anime_hint=True if anime_evidence else None, is_movie_hint=is_movie
    )
    want = query.media_category
    if not want:
        return mc or (None if not r.categories else mc)
    if mc == want:
        return mc
    want_def = C.CATEGORIES[want]
    if mc is None:
        r.false_positive_flags.append("categorie_onzeker")
        return want
    have = C.CATEGORIES[mc]
    if have.kind != want_def.kind:
        if want == "movies-anime" and mc == "tv-anime" and C.TV_ANIME in r.categories:
            return want  # anime films are published under 5070 too (MediaGuard RADARR_ANIME_EXTRA)
        return None
    if have.anime and not want_def.anime:
        return None  # anime result in a normal search: kept apart
    if want_def.anime and not have.anime:
        if list(scopes) == ["normal"]:
            return None
        if not (query.q or query.imdb_id or query.tvdb_id or query.tmdb_id):
            return None  # browsing a category: without anime evidence a mixed-indexer result stays out
        r.false_positive_flags.append("categorie_onzeker")  # specific title asked, no anime evidence in cats
        return want
    return want


def _languages_ok(r: NormalizedRelease, required: list[str], excluded: list[str]) -> bool:
    p = r.parsed
    langs = set(p.audio_languages)
    if p.dual_audio or p.multi_audio:
        return True
    if not langs:
        if required:
            r.false_positive_flags.append("taal_onbekend")
        return True
    if required and not (langs & set(required)):
        return False
    if excluded and (langs & set(excluded)) and not (langs & set(required)):
        return False
    return True


WEAK_FLAGS = ("categorie_onzeker", "geobfusceerd", "verdacht_klein", "taal_onbekend")
FAKE_FLAG = "uitvoerbaar"  # fake release: program/double extension in the name; ranked last, never in the feed


def _flags(r: NormalizedRelease, query: SearchQuery) -> None:
    p = r.parsed
    f = r.false_positive_flags
    if query.season is not None and p.season is not None and p.season != query.season:
        f.append("seizoen_wijkt_af")
    if query.episode is not None and p.episodes and query.episode not in p.episodes and not p.full_season:
        f.append("aflevering_wijkt_af")
    if (
        query.absolute_episode is not None
        and p.absolute_episodes
        and query.absolute_episode not in p.absolute_episodes
    ):
        f.append("absolute_wijkt_af")
    if query.imdb_id and r.imdb_id and r.imdb_id.lower() != query.imdb_id.lower():
        f.append("imdb_wijkt_af")
    if query.tvdb_id and r.tvdb_id and int(r.tvdb_id) != int(query.tvdb_id):
        f.append("tvdb_wijkt_af")
    if query.tmdb_id and r.tmdb_id and int(r.tmdb_id) != int(query.tmdb_id):
        f.append("tmdb_wijkt_af")
    if p.obfuscated:
        f.append("geobfusceerd")
    if r.size_bytes is not None and 0 < r.size_bytes < 20 * 1024 * 1024:
        f.append("verdacht_klein")
    if r.protocol == "torrent" and r.seeders == 0:
        f.append("geen_seeders")
    if is_blacklisted(r.release_key):
        f.append("geblokkeerd")
    fake = releasegate.executable_hint(r.title, media_category=r.media_category)
    if fake:
        f.append(FAKE_FLAG)
        r.extra["release_gate"] = [releasegate.describe(m) for m in fake]
    ids_match = bool(
        (query.imdb_id and r.imdb_id and "imdb_wijkt_af" not in f)
        or (query.tvdb_id and r.tvdb_id and "tvdb_wijkt_af" not in f)
        or (query.tmdb_id and r.tmdb_id and "tmdb_wijkt_af" not in f)
    )
    movie = _wants_movie(query)
    if movie and is_episodic(p):
        f.append("aflevering_geen_film")  # a series episode/pack is never a film
    if (
        _wants_tv(query)
        and (query.episode is not None or query.absolute_episode is not None)
        and not is_episodic(p)
        and p.season is None
    ):
        f.append("nummering_ontbreekt")  # an episode was asked; this release has no numbering at all
    year_bonus = 0.0
    if movie and p.year:
        qy = query_year(query.q)
        if qy is None or abs(p.year - qy) <= 1:
            year_bonus = 0.05 if qy is None else 0.1
        else:
            f.append("jaar_wijkt_af")
    # title similarity (normalised name part vs the asked text) is the dominant factor when text was given
    tm = title_similarity(query.q, r.title) if query.q else None
    r.extra["title_match"] = tm
    if tm is None:
        conf = 0.3 + 0.5 * p.confidence
    else:
        if tm < 0.5 and not ids_match:
            f.append("titel_wijkt_af")
        conf = 0.2 + 0.25 * p.confidence + 0.55 * tm
    conf += (0.2 if ids_match else 0.0) + year_bonus
    conf -= 0.3 * len([x for x in f if x in MISMATCH_FLAGS and x != "titel_wijkt_af"])
    if "aflevering_geen_film" in f:
        conf -= 0.2  # heavy: together with the mismatch weight above −0.5
    conf -= 0.1 * len([x for x in f if x in WEAK_FLAGS])
    r.confidence = round(max(0.0, min(1.0, conf)), 2)
    r.false_positive_flags = sorted(set(f))
    # what the score is made of, so the UI can explain near-identical scores (same title → same certainty)
    r.extra["confidence_basis"] = {
        "title_match": tm,
        "parsed": p.confidence,
        "ids_match": ids_match,
        "year": None if not (movie and p.year) else ("wijkt_af" if "jaar_wijkt_af" in f else "klopt"),
        "warnings": len([x for x in r.false_positive_flags if x in MISMATCH_FLAGS or x in WEAK_FLAGS]),
    }


def _wants_movie(query: SearchQuery) -> bool:
    if query.media_category:
        return C.CATEGORIES[query.media_category].kind == "movie"
    return query.kind == "movie"


def _wants_tv(query: SearchQuery) -> bool:
    if query.media_category:
        return C.CATEGORIES[query.media_category].kind == "tv"
    return query.kind == "tvsearch"


def _not_a_movie(r: NormalizedRelease, query: SearchQuery) -> bool:
    """Explicit SxxEyy numbering in a film category: a series episode, never a film → dropped."""
    return _wants_movie(query) and r.parsed.season is not None and bool(r.parsed.episodes)


def _rank(r: NormalizedRelease, sources: dict[str, dict[str, Any]]) -> float:
    """Confidence (title match dominant, see _flags) first; source reliability scales it mildly; seeders
    only break near-ties."""
    rel = (sources.get(r.source_id) or {}).get("reliability")
    rel = 0.6 if rel is None else float(rel)
    s = r.confidence * (0.7 + 0.3 * rel)
    if r.protocol == "torrent" and r.seeders:
        s += min(0.05, math.log10(1 + r.seeders) / 80)
    if "geblokkeerd" in r.false_positive_flags:
        s -= 1
    return s


def _cache(items: list[NormalizedRelease], sources: dict[str, dict[str, Any]]) -> None:
    if not items:
        return
    ttl = int(S.get("search.result_ttl_h", 24))
    expires = datetime.now(UTC) + timedelta(hours=ttl)
    secrets_by_source: dict[str, str | None] = {}
    rows = []
    for r in items:
        token = secrets.token_urlsafe(12)
        r.extra["token"] = token
        sec = secrets_by_source.setdefault(r.source_id, _source_secret(r.source_id))
        url = strip_secret(r.download_url, sec)
        private = (
            r.private if r.private is not None else bool((sources.get(r.source_id) or {}).get("private"))
        )
        # private-tracker magnets carry passkeys: only keep one when it is the sole way to download
        magnet = strip_secret(r.extra.get("magnet"), sec) if (not private or not url) else None
        data = item_view(r, sources, include_token=True)
        rows.append(
            (
                token,
                r.release_key,
                r.source_id,
                r.protocol,
                r.title[:1000],
                url,
                magnet,
                r.media_category,
                private,
                jsonb(data),
                expires,
            )
        )
    with get_db().tx() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO release_cache(token,release_key,source_id,protocol,title,download_url,magnet,"
                "media_category,private,data,expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                rows,
            )
        conn.execute("DELETE FROM release_cache WHERE expires_at < now()")


def _source_secret(source_id: str) -> str | None:
    try:
        if source_id.startswith("prowlarr:") or source_id == "prowlarr":
            return cb.load_config("prowlarr", require_enabled=False).secrets.get("api_key")
        if source_id.startswith(("direct:", "spotweb:")):
            return get_vault().get(f"indexer.{source_id.split(':', 1)[1]}.api_key")
    except cb.ConnectorNotConfigured:
        return None
    return None


def item_view(
    r: NormalizedRelease, sources: dict[str, dict[str, Any]] | None = None, *, include_token: bool = True
) -> dict[str, Any]:
    """API/UI representation: never upstream download URLs or credentials."""
    d = r.as_dict()
    src = (sources or {}).get(r.source_id) or {}
    private = r.private if r.private is not None else bool(src.get("private"))
    d.pop("download_url", None)
    d["info_url"] = public_link(r.info_url)
    extra = dict(d.get("extra") or {})
    magnet = extra.pop("magnet", None)
    extra.pop("token", None)
    d["extra"] = extra
    d["magnet_url"] = redact_magnet(magnet, private)
    d["private"] = private
    d["source_label"] = src.get("label") or r.source_id
    d["source_reliability"] = src.get("reliability")
    d["also_from"] = extra.get("also_from", [])
    d["publish_date"] = r.publish_date.isoformat() if r.publish_date else None
    d["indexer_tested_at"] = r.indexer_tested_at.isoformat() if r.indexer_tested_at else None
    if include_token:
        d["token"] = r.extra.get("token")
    return d


def _record(report: SourceReport) -> None:
    if report.status not in QUERIED_STATUSES:
        return
    db = get_db()
    labels = {"status": report.status}
    if report.latency_ms is not None:
        outcomes.observe(report.source_id, "search.latency_ms", float(report.latency_ms), labels, db=db)
    outcomes.observe(report.source_id, "search.ok", 1.0 if report.status == "ok" else 0.0, labels, db=db)
    outcomes.observe(
        report.source_id, "search.empty", 1.0 if report.status == "empty" else 0.0, labels, db=db
    )
    outcomes.observe(
        report.source_id, "search.error", 0.0 if report.status in ("ok", "empty") else 1.0, labels, db=db
    )


DROP_TEXT = {
    "scope": "bereik",
    "category": "categorie",
    "not_a_movie": "serie-aflevering in filmcategorie",
    "language": "taal",
    "fake": "nep-release (uitvoerbaar bestand)",
}


def _drop_reason(
    r: NormalizedRelease,
    query: SearchQuery,
    sources: dict[str, dict[str, Any]],
    required: list[str],
    excluded: list[str],
) -> str | None:
    """None = keep (and sets r.media_category); else the reason the result is dropped."""
    scopes = (sources.get(r.source_id) or {}).get("scopes") or ["normal", "anime"]
    if not _scope_ok(query, scopes):
        return "scope"
    mc = _classify(r, query, scopes)
    if query.media_category and mc is None:
        return "category"
    if _not_a_movie(r, query):
        return "not_a_movie"
    r.media_category = mc
    if not _languages_ok(r, required, excluded):
        return "language"
    return None


def _dropped_text(dropped: dict[str, int]) -> str:
    n = sum(dropped.values())
    parts = ", ".join(f"{DROP_TEXT.get(k, k)}: {v}" for k, v in sorted(dropped.items()))
    return f"{n} resultaat/resultaten weggefilterd ({parts})"


def _slow_note(
    rep: SourceReport, timeout: float, sources: dict[str, dict[str, Any]], detail: dict[str, Any]
) -> str:
    """Prowlarr answers only when its slowest indexer did: say so when a search was slow, and name the
    indexers Prowlarr itself measures as slowest (no per-indexer latency is in the search response)."""
    if rep.latency_ms is None or rep.latency_ms < max(3000, 0.5 * timeout * 1000):
        return ""
    ids = detail.get("ids") or []
    slow = []
    for iid in ids:
        meta = (sources.get(f"prowlarr:{iid}") or {}).get("meta") or {}
        avg = meta.get("avg_response_ms")
        if isinstance(avg, (int, float)) and avg >= 2000:
            slow.append((avg, (sources.get(f"prowlarr:{iid}") or {}).get("label") or str(iid)))
    slow.sort(reverse=True)
    note = f"Traag: {rep.latency_ms / 1000:.1f} s van max. {timeout:.0f} s — Prowlarr wacht op zijn traagste indexer"
    if slow:
        note += " (gem. volgens Prowlarr: " + ", ".join(f"{n} {a / 1000:.1f} s" for a, n in slow[:3]) + ")"
    return note + ". "


def _prowlarr_children(
    detail: dict[str, Any],
    raw: list[NormalizedRelease],
    dropped_by_child: dict[str, int],
    sources: dict[str, dict[str, Any]],
) -> list[SourceReport]:
    """Per-indexer rows under the Prowlarr aggregate: results per indexer (from the response's indexerId),
    'empty' for queried indexers without results and 'error' when Prowlarr's indexerstatus shows a failure
    during this search."""
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    for r in raw:
        counts[r.source_id] = counts.get(r.source_id, 0) + 1
        if r.extra.get("indexer"):
            names[r.source_id] = str(r.extra["indexer"])
    labels = {f"prowlarr:{k}": v for k, v in (detail.get("labels") or {}).items()}
    queried = [f"prowlarr:{i}" for i in detail.get("ids") or []] or list(counts)
    failures = {f"prowlarr:{k}": v for k, v in (detail.get("failures") or {}).items()}
    out = []
    for sid in dict.fromkeys([*queried, *counts]):
        label = labels.get(sid) or names.get(sid) or (sources.get(sid) or {}).get("label") or sid
        n = counts.get(sid, 0)
        msg = ""
        if dropped_by_child.get(sid):
            msg = f"{dropped_by_child[sid]} weggefilterd"
        if n:
            status = "ok"
            if ((sources.get(sid) or {}).get("meta") or {}).get("prowlarr_broken"):
                # queried anyway (skip setting off / not yet synced): results are primary, the warning secondary
                msg = "Prowlarr meldt problemen" + (f"; {msg}" if msg else "")
        elif sid in failures:
            status, msg = "error", failures[sid]
        else:
            status = "empty"
        out.append(SourceReport(sid, label, status, count=n, message=msg, parent="prowlarr"))
    order = {"ok": 0, "error": 1, "empty": 2}
    out.sort(key=lambda x: (order.get(x.status, 3), -x.count, x.label.lower()))
    return out


def _order_reports(reports: list[SourceReport]) -> list[SourceReport]:
    """Children directly after their parent row (queried first, then skipped); orphans at the end."""
    top = [r for r in reports if not r.parent]
    present = {r.source_id for r in top}
    out: list[SourceReport] = []
    for r in top:
        out.append(r)
        kids = [c for c in reports if c.parent == r.source_id]
        kids.sort(key=lambda c: c.status.startswith("skipped") or c.status == "unavailable")
        out.extend(kids)
    out.extend(r for r in reports if r.parent and r.parent not in present)
    return out


# ------------------------------------------------------------------ main entry
def _flight_key(
    query: SearchQuery, allowed_kinds: set[str] | None, sort: str, slow: bool
) -> str:
    return "|".join(
        [
            query.fingerprint(),
            query.kind,
            query.media_category or "",
            ",".join(sorted(query.protocols or [])),
            ",".join(query.languages or []),
            ",".join(str(c) for c in (query.newznab_cats or [])),
            ",".join(sorted(allowed_kinds)) if allowed_kinds is not None else "*",
            sort,
            str(query.limit),
            str(query.offset),
            "slow" if slow else "",
        ]
    )


def search(
    query: SearchQuery,
    *,
    trace: list[str] | None = None,
    actor: str = "system",
    origin_trace: origin.Trace | None = None,
    allowed_kinds: set[str] | None = None,
    sort: str = "relevance",
    slow: bool = False,
    per_actor_limit: int | None = None,
    media_ref: str | None = None,
    suitable: Callable[[NormalizedRelease], bool] | None = None,
) -> SearchResult:
    """Fan out, merge and page. ``trace`` = origin nodes already visited before this node (anti-loop);
    ``origin_trace`` is the full inbound trace from the Newznab server. Raises origin.LoopRefused.

    Identical searches that are already running are coalesced: the caller waits for that result instead of
    starting another fan-out (requests carrying an origin trace — Newznab/anti-loop — are never coalesced).
    ``per_actor_limit``: at most that many *different* searches per actor at once (raises SearchBusy).
    ``slow``: the user asked to retry after a slow Prowlarr — one attempt with the longer Prowlarr time-out.
    ``media_ref`` marks a recovery search of the Recovery Engine for that item: indexers on the native engine are
    then searched with the recovery profile, and ``suitable`` (the caller's verdict) only decides whether the
    orchestrator keeps looking. Such a search is never coalesced with another one."""
    if query.media_category and query.media_category not in C.CATEGORIES:
        raise ValueError(f"onbekende categorie {query.media_category}")
    if origin_trace is not None or trace or media_ref:
        return _search(query, trace=trace, origin_trace=origin_trace, allowed_kinds=allowed_kinds, sort=sort,
                       slow=slow, media_ref=media_ref, suitable=suitable)
    key = _flight_key(query, allowed_kinds, sort, slow)
    with _FLIGHT_LOCK:
        flight = _FLIGHTS.get(key)
        leader = flight is None
        if leader:
            if per_actor_limit is not None and _ACTIVE_BY_ACTOR.get(actor, 0) >= per_actor_limit:
                raise SearchBusy(
                    f"Je hebt al {per_actor_limit} zoekopdracht(en) lopen; wacht tot die klaar zijn"
                )
            flight = _FLIGHTS[key] = _Flight()
            _ACTIVE_BY_ACTOR[actor] = _ACTIVE_BY_ACTOR.get(actor, 0) + 1
    assert flight is not None
    if not leader:
        if not flight.done.wait(timeout=timing(slow=slow).budget + 30):
            raise TimeoutError("Een gelijke zoekopdracht loopt nog; probeer het zo opnieuw")
        if flight.error is not None:
            raise flight.error
        assert flight.result is not None
        res = flight.result
        return SearchResult(list(res.items), list(res.sources), res.trace_id, res.total, res.offset, res.limit,
                            list(res.trace))
    try:
        flight.result = _search(query, trace=None, origin_trace=None, allowed_kinds=allowed_kinds, sort=sort,
                                slow=slow)
        return flight.result
    except BaseException as exc:
        flight.error = exc
        raise
    finally:
        with _FLIGHT_LOCK:
            _FLIGHTS.pop(key, None)
            n = _ACTIVE_BY_ACTOR.get(actor, 1) - 1
            if n > 0:
                _ACTIVE_BY_ACTOR[actor] = n
            else:
                _ACTIVE_BY_ACTOR.pop(actor, None)
        flight.done.set()


def _search(
    query: SearchQuery,
    *,
    trace: list[str] | None,
    origin_trace: origin.Trace | None,
    allowed_kinds: set[str] | None,
    sort: str,
    slow: bool,
    media_ref: str | None = None,
    suitable: Callable[[NormalizedRelease], bool] | None = None,
) -> SearchResult:
    tr = origin_trace or origin.start(trace)
    tm = timing(slow=slow)
    tasks, reports = _plan(
        query, tr, allowed_kinds, tm, feed=origin_trace is not None, media_ref=media_ref, suitable=suitable
    )
    timeout = tm.timeout
    results: dict[str, list[NormalizedRelease]] = {}
    by_task: dict[str, SourceReport] = {}
    if tasks:
        pool = ThreadPoolExecutor(max_workers=min(16, len(tasks)), thread_name_prefix="mso-search")
        started: dict[str, float] = {}
        futures: dict[Future[Any], _Task] = {}
        for t in tasks:
            started[t.source_id] = time.monotonic()
            futures[pool.submit(t.run)] = t
        # Prowlarr may retry once within the budget; other sources are bounded by their own time-out.
        has_prowlarr = any(t.source_id == "prowlarr" for t in tasks)
        overall = max(timeout + 5, tm.remaining() + 2) if has_prowlarr else timeout + 5
        if any(t.detail.get("engine") for t in tasks):  # the orchestrator guards its own (longer) search budget
            overall = max(overall, _engine_budget(media_ref) + 5)
        done, not_done = wait(futures, timeout=overall)
        for fut, t in futures.items():
            latency = int((time.monotonic() - started[t.source_id]) * 1000)
            if fut in not_done:
                by_task[t.source_id] = SourceReport(
                    t.source_id,
                    t.label,
                    "timeout",
                    latency_ms=latency,
                    message=f"Geen antwoord binnen {latency / 1000:.0f} s",
                )
                continue
            try:
                items = fut.result()
            except SourceError as exc:
                by_task[t.source_id] = SourceReport(
                    t.source_id, t.label, exc.status, latency_ms=latency, message=redact(exc.message)
                )
                continue
            except Exception as exc:
                LOGGER.warning("zoekbron %s faalde: %s", t.source_id, redact(f"{type(exc).__name__}: {exc}"))
                by_task[t.source_id] = SourceReport(
                    t.source_id, t.label, "error", latency_ms=latency, message=redact(f"{type(exc).__name__}")
                )
                continue
            results[t.source_id] = list(items or [])
            by_task[t.source_id] = SourceReport(
                t.source_id, t.label, "ok" if items else "empty", count=len(items or []), latency_ms=latency
            )
        pool.shutdown(wait=False, cancel_futures=True)
    sources = _source_rows()
    required = list(
        dict.fromkeys(list(S.get("search.required_languages", []) or []) + list(query.languages or []))
    )
    excluded = list(S.get("search.excluded_languages", []) or [])
    merged: list[NormalizedRelease] = []
    dropped_by_child: dict[str, int] = {}
    dropped_by_source: dict[str, dict[str, int]] = {}  # per indexer, for the rows under the engine task
    for sid, items in results.items():
        dropped: dict[str, int] = {}
        for r in items:
            why = _drop_reason(r, query, sources, required, excluded)
            if why:
                dropped[why] = dropped.get(why, 0) + 1
                dropped_by_child[r.source_id] = dropped_by_child.get(r.source_id, 0) + 1
                per = dropped_by_source.setdefault(r.source_id, {})
                per[why] = per.get(why, 0) + 1
                continue
            hop = [] if sid == ENGINE_TASK else [sid]  # the engine task is not a node in the origin graph
            r.trace = [*tr.visited, *hop] + ([r.source_id] if r.source_id != sid else [])
            _flags(r, query)
            if origin_trace is not None and FAKE_FLAG in r.false_positive_flags:
                # a Newznab/Torznab consumer (Prowlarr → Sonarr/Radarr) would grab it unattended: never offered
                dropped["fake"] = dropped.get("fake", 0) + 1
                dropped_by_child[r.source_id] = dropped_by_child.get(r.source_id, 0) + 1
                per = dropped_by_source.setdefault(r.source_id, {})
                per["fake"] = per.get("fake", 0) + 1
                continue
            merged.append(r)
        if dropped and sid in by_task:
            by_task[sid].message = (by_task[sid].message + " " if by_task[sid].message else "") + _dropped_text(
                dropped
            )
    engine: dict[str, Any] | None = None
    for t in tasks:
        rep = by_task[t.source_id]
        if t.detail.get("engine"):
            from mso.features.indexers import registry
            from mso.features.search import native

            outcome = t.detail.get("outcome")
            if outcome is not None:
                engine = native.summary(outcome)
                for child in native.reports(outcome):  # one row per indexer; the aggregate row is not a source
                    if dropped_by_source.get(child.source_id):  # what the filters dropped, per indexer as before
                        child.message = f"{child.message} {_dropped_text(dropped_by_source[child.source_id])}".strip()
                    reports.append(child)
                    _record(child)
                    if child.status in QUERIED_STATUSES:
                        registry.count_usage(child.source_id, queries=1)
                continue
            engine = {"refused": rep.message} if rep.status == "skipped_cycle" else None
            reports.append(rep)
            continue
        if t.source_id == "prowlarr":
            note = _slow_note(rep, timeout, sources, t.detail)
            rep.message = note + rep.message
            tried = t.detail.get("timeouts") or []
            if t.detail.get("retried"):
                if rep.status == "timeout":
                    rep.message = (
                        f"Prowlarr reageert traag: geen antwoord binnen {tried[0]} s en ook niet na automatisch "
                        f"opnieuw proberen met {tried[-1]} s. " + note
                    ).strip()
                else:
                    rep.message = (
                        f"Na automatisch opnieuw proberen met ruimere time-out ({tried[-1]} s; eerste poging "
                        f"{tried[0]} s verliep). " + rep.message
                    ).strip()
            elif rep.status == "timeout" and not t.detail.get("busy") and tried:
                rep.message = (f"Prowlarr reageert traag: geen antwoord binnen {tried[0]} s. " + note).strip()
        reports.append(rep)
        _record(rep)
        if t.source_id == "prowlarr" and rep.status in ("ok", "empty"):
            for child in _prowlarr_children(t.detail, results.get("prowlarr", []), dropped_by_child, sources):
                reports.append(child)
                _record(child)
    reports = _order_reports(reports)
    items = dedupe(merged)

    def real(r: NormalizedRelease) -> bool:  # fakes last in every sort order (they tend to have the most seeders)
        return FAKE_FLAG not in r.false_positive_flags

    if sort == "age":
        items.sort(key=lambda r: (real(r), r.publish_date or datetime.min.replace(tzinfo=UTC)), reverse=True)
    elif sort == "size":
        items.sort(key=lambda r: (real(r), r.size_bytes or 0), reverse=True)
    elif sort == "seeders":
        items.sort(key=lambda r: (real(r), r.seeders or 0), reverse=True)
    else:
        items.sort(
            key=lambda r: (real(r), _rank(r, sources), r.publish_date or datetime.min.replace(tzinfo=UTC)),
            reverse=True,
        )
    total = len(items)
    page = items[query.offset : query.offset + query.limit]
    _cache(page, sources)
    return SearchResult(
        items=page,
        sources=reports,
        trace_id=tr.trace_id,
        total=total,
        offset=query.offset,
        limit=query.limit,
        trace=list(tr.visited),
        engine=engine,
    )


def _engine_budget(media_ref: str | None) -> float:
    from mso import settings_registry as sr
    from mso.features.search_orchestrator import profiles

    key = profiles.RECOVERY if media_ref else str(sr.get("orchestrator.default_profile"))
    return float(profiles.PROFILES.get(key, profiles.PROFILES[profiles.DEFAULT]).time_budget_s)


# ------------------------------------------------------------------ cache + download passthrough
def get_cached(token: str) -> dict[str, Any] | None:
    return get_db().fetchone("SELECT * FROM release_cache WHERE token=%s AND expires_at > now()", (token,))


def fetch_download(token: str) -> Fetched:
    """Fetch the NZB/.torrent for a cached result server-side (SSRF guard, size cap, secret re-injection).
    For magnet-only results returns ``Fetched(final_url=magnet)``."""
    row = get_cached(token)
    if row is None:
        raise LookupError("Resultaat niet (meer) beschikbaar; zoek opnieuw")
    if not row["download_url"] and not row["magnet"]:
        from mso.features.search.backends import BACKENDS

        for b in list(BACKENDS.values()):
            if b.fetch is not None and b.source_id == row["source_id"]:
                return b.fetch(dict(row))
    if (row.get("data") or {}).get("adapter") and row["source_id"].startswith(("direct:", "spotweb:")):
        from mso.features.search import native

        return native.fetch(dict(row), _source_secret(row["source_id"]))  # result of the native engine
    if row["download_url"]:
        url = fill_secret(row["download_url"], _source_secret(row["source_id"]))
        cap = MAX_NZB_BYTES if row["protocol"] == "usenet" else MAX_TORRENT_BYTES
        f = safe_fetch(url, max_bytes=cap)
        if row["source_id"].startswith(("direct:", "spotweb:")):
            from mso.features.indexers import registry

            registry.count_usage(row["source_id"], grabs=1)
        return f
    if row["magnet"]:
        magnet = fill_secret(row["magnet"], _source_secret(row["source_id"]))
        return Fetched(b"", "application/x-bittorrent-magnet", None, final_url=magnet)
    raise LookupError("Geen downloadlink bij dit resultaat")
