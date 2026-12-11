"""Aansluiting van de zoekdienst op de Native Indexer Engine (S1-S3) en de Intelligent Search Orchestrator (S6).

Een indexer uit ``direct_indexers`` loopt via de engine als de rij een ``adapter`` heeft (migratie 0700) of als de
instelling ``search.native_engine`` aan staat, en altijd als de rij een andere toegangsklasse dan K7 draagt; alleen
een K7-bron zonder adapter blijft met de instelling uit op de bestaande directe client. Een zoekvraag gaat
als één geheel door de orchestrator (bronkeuze, zoekbudget, stroomonderbreker, quotum, ontdubbeling, kringregels);
een vraag zonder tekst en zonder id (RSS-volgen van Sonarr/Radarr, de proef van een afnemer) gaat per bron via
``adapter.rss``. Niets hier bevraagt Prowlarr, MediaGuard, Sonarr of Radarr."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mso import settings_registry as sr
from mso.domain import categories as C
from mso.domain import releasegate
from mso.domain.release import NormalizedRelease
from mso.features.costs.imports import is_free_source
from mso.features.indexer_engine import health
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.fetch import Timeouts
from mso.features.search import origin
from mso.features.search import settings as S
from mso.features.search.models import SOURCE_STATUSES, SearchQuery, SourceError, SourceReport
from mso.features.search.urls import Fetched, fill_secret
from mso.features.search_orchestrator import chain, sources
from mso.features.search_orchestrator import recovery as orchestrator_recovery
from mso.features.search_orchestrator import settings as _orchestrator_settings  # noqa: F401 - definieert instellingen
from mso.features.search_orchestrator.models import Indexer, Outcome, SearchRequest
from mso.features.search_orchestrator.service import ORCHESTRATOR

ENGINE_TASK = "engine"
SEARCHED_LIFECYCLES = ("actief", "proef")
_MODES = {"search": "search", "tv-search": "tvsearch", "movie-search": "movie"}
# De zoekdienst en de webinterface kennen alleen de bestaande klassen; de precieze klasse blijft in de melding staan.
_STATUS = {"breaker_open": "backoff", "quota_exhausted": "rate_limited", "not_started": "skipped_scope",
           "not_awaited": "skipped_scope"}


def uses_engine(row: dict[str, Any]) -> bool:
    # een publieke klasse (alles behalve K7) mag nooit op de directe client, ook niet met de instelling uit (R2-1)
    return (bool(row.get("adapter")) or row.get("access_class") != "K7"
            or bool(S.get("search.native_engine", False)))


def searched(row: dict[str, Any]) -> bool:
    """Alleen een actieve indexer of een indexer in proef wordt bevraagd (levenscyclus uit migratie 0700)."""
    return (row.get("lifecycle") or "actief") in SEARCHED_LIFECYCLES


def status_for(engine_status: str) -> str:
    return engine_status if engine_status in SOURCE_STATUSES else _STATUS.get(engine_status, "error")


def is_listing(query: SearchQuery) -> bool:
    """Een vraag zonder tekst en zonder id: de nieuwste releases (RSS)."""
    return not (query.q or query.imdb_id or query.tvdb_id or query.tmdb_id)


def _protocol(row: dict[str, Any]) -> str:
    return "torrent" if row["kind"] == "torznab" else "usenet"


def _bound(row: dict[str, Any]) -> tuple[Any, Any, float]:
    adapter, ctx = health.bind(row)
    timeout = min(float(row["timeout_s"]), float(S.get("search.timeout_s", 15)))  # de instelling begrenst elke bron
    ctx.fetch_options.setdefault("timeouts", Timeouts(connect_s=min(5.0, timeout), first_byte_s=min(15.0, timeout),
                                                      total_s=timeout))
    return adapter, ctx, timeout


def _cats(query: SearchQuery) -> tuple[int, ...]:
    """De gevraagde Newznab-categorieën, en anders die van de doelgroep (gelijk aan de directe client)."""
    return tuple(query.newznab_cats or (C.newznab_for(query.media_category) if query.media_category else ()))


_Learned = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...] | None]
_LEARNED: dict[tuple[str, str], _Learned] = {}


def _learn_caps(row: dict[str, Any], adapter: Any, ctx: Any) -> _Learned:
    """Zoekvormen en id's van een indexer zonder bewaarde capabilities: zonder dat weet de planner niet welke id's
    en zoekvormen de bron kent en slaat hij een vraag op alleen een id over. Eén verzoek via de eigen adapter, en
    alleen bij een vraag met een id of met tvsearch/movie (het telt mee in de limiet van de bron).

    shortcut: onthouden per proces (na een herstart één verzoek per indexer); bewaar het in ``direct_indexers.caps``
    zodra de gezondheidscontrole van de engine die kolom vult.
    """
    key = (row["slug"], row["url"])
    if key not in _LEARNED and adapter is not None:
        try:
            caps = adapter.capabilities(ctx)
            _LEARNED[key] = (tuple(caps.search_modes), tuple(sorted(caps.id_params)), caps.text_modes)
        except Exception:  # onbekend blijft onbekend: de zoekvraag zelf benoemt de fout van de bron
            return tuple(_MODES.values()), (), None
    return _LEARNED.get(key, (tuple(_MODES.values()), (), None))


def indexer(row: dict[str, Any], *, learn: bool = False, hint: dict[str, Any] | None = None) -> Indexer:
    """Eén rij als bevraagbare bron voor de orchestrator, met de adapter uit ``health.bind``."""
    adapter, ctx, timeout = _bound(row)
    searching = (row.get("caps") or {}).get("searching") or {}
    modes = tuple(m for k, m in _MODES.items() if (searching.get(k) or {}).get("available")) or tuple(_MODES.values())
    ids = tuple(sorted({p for v in searching.values() for p in v.get("params") or [] if p.endswith("id")}))
    texts: tuple[str, ...] | None = None
    # een RSS-feed of definitie kent haar zoekvormen zonder verzoek: zo vraagt de planner een feed nooit om tekst
    # (overgeslagen als skipped_scope) en een definitie alleen in de vormen die zij declareert
    if not searching and (learn or (row.get("adapter") or row["kind"]) in ("rss", "definition")):
        modes, ids, texts = _learn_caps(row, adapter, ctx)
    protocol = _protocol(row)
    return Indexer(
        source_id=ctx.source_id, label=row["label"], protocol=protocol,
        run=sources.adapter_run(adapter, ctx) if adapter else sources._unavailable,
        unusable="" if adapter else f"Geen bruikbare adapter '{row.get('adapter') or row['kind']}' voor deze indexer",
        upstream=sources.upstream(row["url"], row.get("api_path") or ""), id_params=ids, search_modes=modes,
        text_modes=texts, scopes=tuple(row["scopes"] or ()), limits=ctx.limits, timeout_s=timeout,
        enabled=bool(row["enabled"]),
        free=is_free_source("torrent_indexer" if protocol == "torrent" else "nzb_indexer", row["private"]),
        via_engine=True, **sources.hint_fields(hint))


def request(query: SearchQuery, trace: origin.Trace, *, feed: bool, media_ref: str | None, limit: int) -> SearchRequest:
    """De vraag van de zoekdienst in de vorm van de orchestrator. Een absoluut afleveringsnummer gaat apart mee: de
    bron krijgt het als aflevering (zoals de directe client), de koppeling rekent er niet op af en de bestaande
    nummeringscontrole van de zoekdienst beoordeelt het na het zoeken."""
    me = origin.self_node()
    return SearchRequest(
        kind=query.kind, titles=(query.q,) if query.q else (), season=query.season, episode=query.episode,
        absolute_episode=query.absolute_episode if query.kind == "tvsearch" else None,
        media_category=query.media_category, categories=_cats(query),
        protocols=frozenset(query.protocols) if query.protocols else None, imdb_id=query.imdb_id,
        tmdb_id=query.tmdb_id, tvdb_id=query.tvdb_id, limit=min(max(limit, 1), 500),
        origin="herstel" if media_ref else "feed" if feed else "ui",
        visited=tuple(v for v in trace.visited if v != me), media_ref=media_ref)


def search(query: SearchQuery, trace: origin.Trace, rows: list[dict[str, Any]], *, feed: bool, limit: int,
           media_ref: str | None = None, suitable: Callable[[NormalizedRelease], bool] | None = None) -> Outcome:
    """Eén zoekvraag via de orchestrator over de gegeven indexers. Met ``media_ref`` is het een
    herstelzoekopdracht (profiel van de Recovery Engine; ``suitable`` is het oordeel van de vrager). Gooit
    ``SourceError`` bij een geweigerde of ongeldige vraag; een bron die faalt staat in ``Outcome.sources``."""
    graph = origin.build_graph()

    def check(source_id: str) -> str:
        decision = origin.check_target(graph, trace, source_id)
        return "" if decision.allowed else decision.message

    try:
        req = request(query, trace, feed=feed, media_ref=media_ref, limit=limit)
        # alleen bij een id of een eigen zoekvorm moet de planner weten wat de bron kent
        needs_caps = bool(req.imdb_id or req.tmdb_id or req.tvdb_id) or req.kind != "search"
        hints = sources.autopilot_hints()  # ontzien en zoekvolgorde van de Indexer Autopilot (audit N5, N4)
        indexers = [indexer(row, learn=needs_caps, hint=hints.get(row["slug"])) for row in rows]
        scores, weights, cfg = sources.load_scores(req.media_category)
        ORCHESTRATOR.max_sources = int(sr.get("orchestrator.max_sources"))
        kw: dict[str, Any] = {"target_check": check, "trial_cfg": cfg, "me": origin.self_node(),
                              "max_hops": origin.max_hops()}
        if media_ref:
            return orchestrator_recovery.find_candidates(
                req, indexers, media_ref=media_ref, suitable=suitable or (lambda _: True), scores=scores,
                weights=weights, **kw)
        return ORCHESTRATOR.search(str(sr.get("orchestrator.default_profile")), req, indexers, scores, weights, **kw)
    except chain.Refused as exc:
        raise SourceError("skipped_cycle", f"{exc.code}: {exc.message}") from None
    except (ValueError, KeyError) as exc:
        raise SourceError("error", f"Ongeldige zoekvraag voor de eigen indexers: {exc}") from None


def listing(row: dict[str, Any], query: SearchQuery, limit: int) -> list[NormalizedRelease]:
    """De nieuwste releases van één indexer via ``adapter.rss`` (één verzoek, geen herhaling)."""
    adapter, ctx, _ = _bound(row)
    if adapter is None:
        raise SourceError("error", f"Geen bruikbare adapter '{row.get('adapter') or row['kind']}' voor deze indexer")
    try:
        items = adapter.parse(adapter.rss(ctx, list(_cats(query)), min(max(limit, 1), 100)))
    except EngineError as exc:
        if not getattr(exc, "recorded", False):
            ctx.breakers.record(ctx.source_id, exc.status, exc.error.retry_after_s)
        raise SourceError(status_for(exc.status), f"{exc.status}: {exc.error.message}") from None
    protocol = _protocol(row)
    for r in items:
        r.source_id = ctx.source_id
    return [r for r in items if r.protocol == protocol]


def reports(outcome: Outcome) -> list[SourceReport]:
    """De uitslag per bron in de klassen van de zoekdienst."""
    out = []
    for s in outcome.sources:
        status = status_for(s.status)
        message = s.message if status == s.status or not s.message else f"{s.status}: {s.message}"
        out.append(SourceReport(s.source_id, s.label, status, count=s.count, latency_ms=s.latency_ms,
                                message=message or ("" if status == s.status else s.status)))
    return out


def summary(outcome: Outcome) -> dict[str, Any]:
    """Wat de vrager (o.a. de Recovery Engine) van de orchestrator terugkrijgt naast de resultaten zelf."""
    return {"profile": outcome.profile, "rounds": list(outcome.rounds), "sufficient": outcome.sufficient,
            "suitable": outcome.suitable, "fallback_used": outcome.fallback_used, "cached": outcome.cached,
            "budget": outcome.budget, "not_selected": list(outcome.not_selected),
            "decision_owner": outcome.decision_owner}


def fetch(cached: dict[str, Any], secret: str | None) -> Fetched:
    """NZB, .torrent of magnet voor een resultaat uit de engine, via ``resolve_download`` van de adapter (sleutel
    alleen naar de eigen oorsprong, elk tussendoel opnieuw gecontroleerd, inhoud gekeurd). ``LookupError`` als de
    indexer niet meer bestaat."""
    from mso.features.indexers import registry

    row = registry.get_row(cached["source_id"].split(":", 1)[1])
    adapter, ctx, _ = _bound(row) if row else (None, None, 0.0)
    if adapter is None:
        raise LookupError("De indexer van dit resultaat bestaat niet meer of heeft geen adapter")
    data = cached.get("data") or {}
    release = NormalizedRelease(
        protocol=cached["protocol"], source_id=cached["source_id"], origin=str(data.get("origin") or "direct"),
        title=cached["title"], guid=str(data.get("guid") or cached["release_key"]),
        download_url=fill_secret(cached["download_url"], secret) if cached.get("download_url") else None,
        infohash_v1=data.get("infohash_v1"), media_category=cached.get("media_category"))
    if cached.get("magnet"):
        release.extra["magnet"] = fill_secret(cached["magnet"], secret)
    try:
        got = adapter.resolve_download(ctx, release)
    except EngineError as exc:
        refused = getattr(exc, "refused", None)
        if isinstance(refused, releasegate.Refused):  # de vrager meldt de weigering met reden, als voorheen
            raise refused from None
        raise
    registry.count_usage(cached["source_id"], grabs=1)
    if got.kind == "magnet":
        return Fetched(b"", "application/x-bittorrent-magnet", None, final_url=got.magnet)
    return Fetched(got.body, got.content_type, None)
