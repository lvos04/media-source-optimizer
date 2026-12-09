"""Meetlaag: leest de bestaande tabellen, rekent de dimensies per bron en doelgroep uit en bewaakt de proef.

Bronnen van metingen (alleen wat werkelijk is vastgelegd):

* ``observations`` + ``observations_hourly``: ``search.ok`` (met ``labels.status``), ``search.latency_ms``,
  ``search.false_positive``, ``health.ok`` en de eigen metingen ``scoring.<dimensie>`` (zie ``record``);
* ``download_outcomes``: downloadsucces, mislukte downloads, bestandsbeschikbaarheid, vals-positief;
* ``direct_indexers`` + ``indexer_usage``: dagquotum en wachtstand; ``services``: kosten; ``sources``: bereik.

Bestaande zoekmetingen hebben nog geen doelgroep in hun labels en tellen daarom alleen in het totaal. Een schrijver
die ``labels.category`` (en ``labels.tags``) meegeeft, vult ook de doelgroepscores.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from mso import jobs, state
from mso.audit import audit
from mso.db import get_db
from mso.domain import outcomes
from mso.features.costs.imports import is_free_source
from mso.features.indexers.reliability import latency_factor
from mso.features.scoring import dimensions as D
from mso.features.scoring import explain, trial
from mso.features.scoring import settings as S

INDEXER_KINDS = ["nzb_indexer", "torrent_indexer", "spotweb", "header_index"]
RECORDABLE = ("result_quality", "unique_results", "category_accuracy", "suspicious", "duplicates")
CONTENT_FAILURES = ("false_positive", "rejected_quality", "unpack_failed", "encrypted")
AVAILABILITY_FAILURES = ("no_retention", "incomplete", "stalled")
SCOPE_CATEGORIES = {"normal": ("films", "series"), "anime": ("animefilms", "animeseries")}
UHD = r"(2160p|\m4k\M|\muhd\M)"
STATE_KEY = "scoring.trials"
JOB = "scoring.trials"

Data = dict[str, dict[str, dict[str, D.Measurement]]]  # bron → doelgroep → dimensie

_OBSERVATIONS = (
    "SELECT subject, metric, labels->>'status' AS status, labels->>'category' AS category, labels->'tags' AS tags, "
    " recent, sum(v) AS s, sum(n) AS n FROM ("
    " SELECT subject, metric, labels, coalesce(value, 0) AS v, coalesce((labels->>'n')::numeric, 1) AS n, "
    "  ts > now() - make_interval(days => %(w)s) AS recent FROM observations "
    "  WHERE metric = ANY(%(m)s) AND ts > now() - make_interval(days => %(h)s) "
    " UNION ALL "
    " SELECT subject, metric, labels, coalesce(sum, 0), n * coalesce((labels->>'n')::numeric, 1), "
    "  hour > now() - make_interval(days => %(w)s) FROM observations_hourly "
    "  WHERE metric = ANY(%(m)s) AND hour > now() - make_interval(days => %(h)s)) o "
    "GROUP BY 1, 2, 3, 4, 5, 6"
)


def languages(cfg: dict[str, Any]) -> list[str]:
    from mso.features.search import settings as search_settings

    return list(cfg["audio_languages"] or search_settings.get("search.required_languages", []) or [])


def record(source_id: str, dimension: str, successes: int, n: int, *, category: str | None = None,
           tags: list[str] | None = None) -> None:
    """Leg een meting vast voor een dimensie die MSO nog nergens anders meet: ``successes`` uit ``n``.

    ``category`` is een bibliotheekcategorie (``movies``, ``tv``, ``movies-anime``, ``tv-anime``) of een doelgroep;
    ``tags`` zijn extra doelgroepen (``4k``, ``oud``, ``nieuw``, ``audio:<taal>``)."""
    if dimension not in RECORDABLE:
        raise ValueError(f"dimensie {dimension!r} wordt niet via record() gemeten")
    if n <= 0 or not 0 <= successes <= n:
        raise ValueError("verwacht 0 <= successes <= n en n > 0")
    labels: dict[str, Any] = {"n": int(n)}
    if category:
        labels["category"] = category
    if tags:
        labels["tags"] = sorted(set(tags))
    outcomes.observe(source_id, f"scoring.{dimension}", float(successes), labels)


def _targets(category: str | None, tags: Any, valid: dict[str, str]) -> set[str]:
    out = {D.TOTAL}
    if category:
        c = D.LIBRARY.get(category, category)
        out.add(c if c in valid and c != D.TOTAL else "overig")
    for t in tags if isinstance(tags, list) else []:
        if t in valid and t not in (D.TOTAL, "overig"):
            out.add(t)
    return out


def collect(cfg: dict[str, Any], valid: dict[str, str]) -> tuple[Data, dict[str, dict[str, Any]]]:
    db = get_db()
    window, history = int(cfg["window_d"]), max(int(cfg["history_window_d"]), int(cfg["window_d"]))
    sources = {r["id"]: r for r in db.fetchall(
        "SELECT s.id, s.kind, s.label, s.scopes, s.private, s.enabled, s.created_at, d.daily_quota, "
        " coalesce(u.queries, 0) AS used, coalesce(d.backoff_until > now(), false) AS blocked "
        "FROM sources s LEFT JOIN direct_indexers d ON s.id = 'direct:' || d.slug "
        "LEFT JOIN indexer_usage u ON u.source_id = s.id AND u.day = CURRENT_DATE "
        "WHERE s.kind = ANY(%s) ORDER BY s.id", (INDEXER_KINDS,))}
    data: Data = {sid: defaultdict(lambda: defaultdict(D.Measurement)) for sid in sources}
    flags: dict[str, float] = defaultdict(float)
    recorded: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])  # verdacht: [schoon, n]
    grabs: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])  # [vals-positief, n]
    successes: dict[str, float] = defaultdict(float)

    metrics = ["search.ok", "search.false_positive", "health.ok", *(f"scoring.{k}" for k in RECORDABLE)]
    for r in db.fetchall(_OBSERVATIONS, {"w": window, "h": history, "m": metrics}):
        sid, metric, status = r["subject"], r["metric"], r["status"]
        if sid not in data:
            continue
        s, n = float(r["s"]), float(r["n"])
        cats = _targets(r["category"], r["tags"], valid)
        if metric == "search.ok" and status != "category_error":  # categoriefout is vraaggebonden (reliability.py)
            answered = s if status is None else (n if status in ("ok", "empty") else 0.0)
            data[sid][D.TOTAL]["history"].add(answered, n)
            for c in cats if r["recent"] else ():
                data[sid][c]["uptime"].add(answered, n)
                if status in ("ok", "empty"):
                    data[sid][c]["relevance"].add(n if status == "ok" else 0.0, n)
        if metric == "search.ok" and r["recent"] and status is not None:
            for c in cats:
                data[sid][c]["api_reliability"].add(0.0 if status in ("auth_error", "category_error") else n, n)
        if not r["recent"] or metric == "search.ok":
            continue
        if metric == "health.ok":
            data[sid][D.TOTAL]["maintenance"].add(min(s, n), n)
        elif metric == "search.false_positive":
            flags[sid] += n
        elif metric == "scoring.suspicious":
            for c in cats:
                recorded[sid, c][0] += min(s, n)
                recorded[sid, c][1] += n
        else:
            for c in cats:
                data[sid][c][metric.removeprefix("scoring.")].add(min(s, n), n)

    for r in db.fetchall(
            "SELECT subject, labels->>'category' AS category, grouping(labels->>'category') AS is_total, "
            " percentile_cont(0.5) WITHIN GROUP (ORDER BY value) AS p50, "
            " percentile_cont(0.95) WITHIN GROUP (ORDER BY value) AS p95, count(*) AS n "
            "FROM observations WHERE metric = 'search.latency_ms' AND value IS NOT NULL "
            " AND ts > now() - make_interval(days => %s) GROUP BY subject, ROLLUP (labels->>'category')", (window,)):
        if r["subject"] not in data or not (r["is_total"] or r["category"]):
            continue
        cat = D.TOTAL if r["is_total"] else next(iter(_targets(r["category"], None, valid) - {D.TOTAL}))
        data[r["subject"]][cat]["latency"] = D.Measurement(
            n=r["n"], value=latency_factor(r["p50"]),
            detail={"median_ms": round(r["p50"]), "p95_ms": round(r["p95"])})

    for r in db.fetchall(
            "SELECT source_id, media_category, title ~* %s AS uhd, status, failure_reason, count(*) AS n "
            "FROM download_outcomes WHERE source_id IS NOT NULL AND status IN ('success', 'failed') "
            f"AND {outcomes.outcome_at()} > now() - make_interval(days => %s) GROUP BY 1, 2, 3, 4, 5",
            (UHD, window)):
        sid, n, reason = r["source_id"], float(r["n"]), r["failure_reason"]
        if sid not in data:
            continue
        ok = r["status"] == "success"
        successes[sid] += n if ok else 0.0
        for c in {D.TOTAL, D.LIBRARY.get(r["media_category"], "overig"), *(["4k"] if r["uhd"] else [])}:
            data[sid][c]["download_success"].add(n if ok else 0.0, n)
            data[sid][c]["failed_downloads"].add(0.0 if reason in CONTENT_FAILURES else n, n)
            data[sid][c]["file_availability"].add(0.0 if reason in AVAILABILITY_FAILURES else n, n)
            grabs[sid, c][0] += n if reason == "false_positive" else 0.0
            grabs[sid, c][1] += n

    for sid, c in {*grabs, *recorded, *((s, D.TOTAL) for s in flags)}:
        clean, rec_n = recorded[sid, c]
        fp, grab_n = grabs[sid, c]
        bad = fp + (rec_n - clean) + (flags[sid] if c == D.TOTAL else 0.0)
        n = max(grab_n + rec_n, bad)  # een melding zonder bekende grab telt als één beoordeeld resultaat
        data[sid][c]["suspicious"] = D.Measurement(n=n, s=n - bad)

    services: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in db.fetchall("SELECT source_id, billing, amount_cents, price_missing FROM services "
                         "WHERE active AND source_id IS NOT NULL ORDER BY id"):
        services[r["source_id"]].append(r)
    for sid, src in sources.items():
        total = data[sid][D.TOTAL]
        if src["daily_quota"] is not None:
            quota, used = int(src["daily_quota"]), int(src["used"])
            total["api_quota"] = D.Measurement(n=1, value=1.0 if not quota else 1 - min(1.0, used / quota),
                                               detail={"quota": quota, "used": used})
        cost = _cost(services.get(sid, []), src, successes[sid], window, int(cfg["cost_reference_cents"]))
        if cost is not None:
            total["cost"] = cost
        supported = [c for scope in src["scopes"] or [] for c in SCOPE_CATEGORIES.get(scope, ())]
        total["category_support"] = D.Measurement(
            n=1, value=len(supported) / 4, detail={"categories": [valid[c] for c in supported], "of": 4})
        for c in D.LIBRARY.values():
            data[sid][c]["category_support"] = D.Measurement(n=1, value=float(c in supported),
                                                             detail={"supported": c in supported})
        for dim in D.DIMENSIONS:
            if dim.source_wide and dim.key in total:
                for c in valid:
                    data[sid][c][dim.key] = total[dim.key]
    return data, sources


def _cost(rows: list[dict[str, Any]], src: dict[str, Any], succeeded: float, window: int,
          reference_cents: int) -> D.Measurement | None:
    """Gratis = 1; betaald = kosten per gelukte download in het venster; prijs onbekend = niet gemeten."""
    free = D.Measurement(n=1, value=1.0, detail={"free": True})
    if not rows:
        return free if is_free_source(src["kind"], src["private"]) else None
    monthly = 0.0
    for r in rows:
        if r["billing"] == "free":
            continue
        if r["price_missing"] or r["billing"] == "block":  # blokprijs is geen maandbedrag
            return None
        monthly += r["amount_cents"] / (12 if r["billing"] == "yearly" else 1)
    if monthly == 0:
        return free
    if succeeded <= 0:
        return None
    per = monthly * window / 30 / succeeded
    return D.Measurement(n=succeeded, value=reference_cents / (reference_cents + per),
                         detail={"free": False, "monthly_cents": round(monthly), "successes": int(succeeded),
                                 "per_success_cents": round(per)})


def _priors(data: Data, sources: dict[str, dict[str, Any]]) -> dict[tuple[str, str, str], float]:
    """Gemiddelde van de bronnen van dezelfde soort en doelgroep (A §6.3); zonder metingen 0,5."""
    pool: dict[tuple[str, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
    for sid, cats in data.items():
        for c, dims in cats.items():
            for key, m in dims.items():
                if D.BY_KEY[key].kind == "ratio":
                    pool[sources[sid]["kind"], c, key][0] += min(m.s, m.n)
                    pool[sources[sid]["kind"], c, key][1] += m.n
    return {k: s / n for k, (s, n) in pool.items() if n > 0}


def _trial(src: dict[str, Any], results: dict[str, dict[str, Any]], st: dict[str, Any] | None,
           cfg: dict[str, Any]) -> dict[str, Any]:
    if st and src["id"] in st["decisions"]:
        return st["decisions"][src["id"]]
    if not st or src["created_at"] < datetime.fromisoformat(st["since"]):
        return {"status": trial.ESTABLISHED,
                "reason": "Bestond al voordat de proefperiodes begonnen; er loopt geen proef voor deze bron."}
    age = (datetime.now(UTC) - src["created_at"]).total_seconds() / 86400
    return trial.evaluate(age_days=age, searches=results["history"]["n"], availability=results["uptime"]["lower"],
                          relevance=results["relevance"]["lower"], clean=results["suspicious"]["lower"],
                          blocked=bool(src["blocked"]), cfg=cfg)


def compute() -> dict[str, Any]:
    """Alle scores: per bron de proefstand en per doelgroep het uitlegobject."""
    cfg = S.load()
    valid = D.categories(languages(cfg))
    data, sources = collect(cfg, valid)
    priors = _priors(data, sources)
    st = state.get_state(STATE_KEY)
    weight, pinned = float(cfg["prior_weight"]), set(cfg["pinned_sources"])
    window, history = int(cfg["window_d"]), max(int(cfg["history_window_d"]), int(cfg["window_d"]))
    items = []
    for sid, src in sources.items():
        evaluated = {c: [D.evaluate(dim, data[sid][c].get(dim.key), priors.get((src["kind"], c, dim.key), 0.5),
                                    weight) for dim in D.DIMENSIONS] for c in valid}
        tr = _trial(src, {r["key"]: r for r in evaluated[D.TOTAL]}, st, cfg)
        in_trial = tr["status"] in trial.IN_TRIAL
        items.append({
            "source_id": sid, "label": src["label"], "kind": src["kind"], "enabled": src["enabled"],
            "pinned": sid in pinned, "trial": tr,
            "scores": {c: explain.build(source_label=src["label"], category_label=valid[c], results=evaluated[c],
                                        weights=cfg["weights"], window_days=window, history_days=history,
                                        in_trial=in_trial) for c in valid}})
    return {"window_days": window, "history_window_days": history, "categories": valid, "items": items,
            "trial_budget": {"traffic_pct": cfg["trial_traffic_pct"], "max_per_day": cfg["trial_max_per_day"]}}


def ranked(result: dict[str, Any], category: str) -> list[dict[str, Any]]:
    """Volgorde voor één doelgroep: vastgezet eerst, dan op score; zonder score achteraan (nooit als 0)."""
    def key(item: dict[str, Any]) -> tuple[Any, ...]:
        score = item["scores"][category]["score"]
        return (not item["pinned"], score is None, -(score or 0.0), item["source_id"])

    return sorted(result["items"], key=key)


def decide_trials() -> dict[str, Any]:
    """Leg een promotie of afwijzing één keer vast; daarna verandert de proefstand van die bron niet meer."""
    st = state.get_state(STATE_KEY) or {"since": datetime.now(UTC).isoformat(), "decisions": {}}
    state.set_state(STATE_KEY, st)
    decided = {}
    for item in compute()["items"]:
        tr = item["trial"]
        if tr["status"] in trial.FINAL and item["source_id"] not in st["decisions"]:
            decided[item["source_id"]] = {**tr, "decided_at": datetime.now(UTC).isoformat()}
            audit("systeem", "scoring.trial_decided", f"Proef {item['label']}: {tr['status']}",
                  target=item["source_id"], detail=tr)
    if decided:
        st["decisions"].update(decided)
        state.set_state(STATE_KEY, st)
    return {"decided": {sid: d["status"] for sid, d in decided.items()}}


@jobs.handler(JOB)
def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    return decide_trials()


jobs.every(JOB, 3600)
