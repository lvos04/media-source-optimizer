"""Koppeling met de database: de indexers uit ``direct_indexers`` als bevraagbare bronnen (via de adapters van S1)
en de S5-scores voor de doelgroep van de vraag. Alleen lezen."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from mso.db import get_db
from mso.domain.release import NormalizedRelease
from mso.features.costs.imports import is_free_source
from mso.features.indexer_engine import health
from mso.features.indexer_engine.contract import Adapter, AdapterContext
from mso.features.indexer_engine.contract import SearchQuery as EngineQuery
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.fetch import Timeouts
from mso.features.scoring import dimensions as D
from mso.features.scoring import engine as scoring
from mso.features.scoring import settings as scoring_settings
from mso.features.scoring import trial
from mso.features.search import origin
from mso.features.search_orchestrator.models import Indexer, SearchRequest, SourceScore

SCORES_TTL_S = 300.0  # scores veranderen per uur, niet per zoekvraag (architectuur §15.2)
_MODES = {"search": "search", "tv-search": "tvsearch", "movie-search": "movie"}
_scores: dict[str, tuple[float, Any]] = {}
_lock = threading.Lock()


def upstream(url: str, api_path: str = "") -> str:
    p = urlsplit(url)
    port = p.port or (443 if p.scheme == "https" else 80)
    return f"{(p.hostname or '').lower()}:{port}{p.path.rstrip('/')}{api_path.rstrip('/')}".lower()


def adapter_run(adapter: Adapter, ctx: AdapterContext) -> Callable[[EngineQuery], list[NormalizedRelease]]:
    """Eén zoekverzoek via het adaptercontract; elke fout wordt een ``EngineError`` in een vaste klasse."""
    note = getattr(adapter, "observe", None) or (lambda *a: None)  # ``definition`` meldt zijn uitkomst (N3)

    def run(query: EngineQuery) -> list[NormalizedRelease]:
        try:
            found = adapter.parse(adapter.search(ctx, query))
        except EngineError as exc:
            note(exc.status)
            raise
        except Exception as exc:
            err = adapter.classify(exc)
            note(err.status)
            raise EngineError(err.status, err.message, err.retry_after_s) from None
        note("ok", len(found))
        return found
    return run


def autopilot_hints() -> dict[str, dict[str, Any]]:
    """``search_hints`` van de Indexer Autopilot per slug: ``spared`` (nu ontzien) en ``priority`` (zoekvolgorde).
    Zonder Autopilot-toestand of bij een fout: geen hints; het zoeken mag er nooit op stuklopen."""
    try:
        from mso.features.indexer_autopilot.api import AUTOPILOT  # laat: de Autopilot leest zelf dit pakket niet

        return AUTOPILOT.search_hints()
    except Exception:
        return {}


def hint_fields(hint: Mapping[str, Any] | None) -> dict[str, Any]:
    return {"spared": bool(hint and hint.get("spared")), "autopilot_priority": (hint or {}).get("priority")}


def _unavailable(_: EngineQuery) -> list[NormalizedRelease]:
    raise EngineError("error", "Geen adapter voor deze bron")


def load_indexers() -> list[Indexer]:
    out = []
    hints = autopilot_hints()
    for row in get_db().fetchall(
            "SELECT slug, kind, label, url, api_path, enabled, scopes, private, rate_per_min, daily_quota, timeout_s, "
            "caps, adapter, definition_id, access_class, auth_kind FROM direct_indexers ORDER BY slug"):
        adapter, ctx = health.bind(row)  # dezelfde binding als de zoekdienst: klasse, adapter en veldtoewijzing
        timeout = float(row["timeout_s"])
        ctx.fetch_options.setdefault("timeouts", Timeouts(connect_s=min(5.0, timeout), first_byte_s=min(15.0, timeout),
                                                          total_s=timeout))
        searching = (row["caps"] or {}).get("searching") or {}
        modes = tuple(m for k, m in _MODES.items() if (searching.get(k) or {}).get("available")) or tuple(
            _MODES.values())
        ids = tuple(sorted({p for v in searching.values() for p in v.get("params") or [] if p.endswith("id")}))
        protocol = "torrent" if row["kind"] == "torznab" else "usenet"
        out.append(Indexer(
            source_id=ctx.source_id, label=row["label"], protocol=protocol,
            run=adapter_run(adapter, ctx) if adapter else _unavailable,
            unusable="" if adapter else f"Geen adapter aangemeld voor de soort '{row['adapter'] or row['kind']}'",
            upstream=upstream(row["url"], row["api_path"]), id_params=ids, search_modes=modes,
            scopes=tuple(row["scopes"] or ()), limits=ctx.limits, timeout_s=timeout, enabled=bool(row["enabled"]),
            free=is_free_source("torrent_indexer" if protocol == "torrent" else "nzb_indexer", row["private"]),
            via_engine=True, **hint_fields(hints.get(row["slug"]))))
    return out


def load_scores(media_category: str | None) -> tuple[dict[str, SourceScore], dict[str, float], dict[str, Any]]:
    """``(scores per bron voor de doelgroep, gewichten, proefinstellingen)``. Heeft een bron voor de doelgroep nog
    geen gemeten score, dan telt zijn totaalscore (bestaande zoekmetingen hebben nog geen doelgroep)."""
    category = D.LIBRARY.get(media_category or "", D.TOTAL)
    with _lock:
        cached = _scores.get(category)
        if cached and cached[0] > time.monotonic():
            return cached[1]
    result, cfg = scoring.compute(), scoring_settings.load()
    scores = {}
    for item in result["items"]:
        sc = item["scores"].get(category) or item["scores"][D.TOTAL]
        if sc["score"] is None:
            sc = item["scores"][D.TOTAL]
        in_trial = item["trial"]["status"] in trial.IN_TRIAL
        field = "estimate" if in_trial else "lower"
        scores[item["source_id"]] = SourceScore(
            score=sc["score"], dims={d["key"]: d[field] for d in sc["dimensions"] if d["measured"]},
            estimate=sc["estimate"], lower=sc["lower"], in_trial=in_trial, pinned=item["pinned"])
    value = (scores, cfg["weights"], cfg)
    with _lock:
        _scores[category] = (time.monotonic() + SCORES_TTL_S, value)
    return value


def reset() -> None:
    with _lock:
        _scores.clear()


def graph_check(req: SearchRequest) -> Callable[[str], str]:
    """De bestaande bron-graaf (``search/origin.py``) als extra kringcontrole: een bron die terug kan komen bij
    een knoop uit de keten (bijv. een indexeradres dat naar MSO zelf wijst) wordt overgeslagen."""
    graph = origin.build_graph()
    trace = origin.Trace(visited=[*req.visited, origin.self_node()], hop_count=len(req.visited))

    def check(source_id: str) -> str:
        decision = origin.check_target(graph, trace, source_id)
        return "" if decision.allowed else decision.message
    return check
