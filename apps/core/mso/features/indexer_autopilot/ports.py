"""Koppeling van het onderhoud met de rest van MSO: de eigen indexers (registry), de ontdekking (S4), de scores (S5)
en de definities (S3). Alleen hier staat SQL buiten de eigen tabellen; de motor kent alleen deze methoden, zodat
tests een nep-koppeling gebruiken. Er wordt niets verwijderd: uitzetten en aanzetten lopen via ``registry.save``.
"""

from __future__ import annotations

import time
from typing import Any

from mso import jobs
from mso import settings_registry as sr
from mso.db import get_db
from mso.features.discovery import catalog, workflow
from mso.features.discovery import inbox as discovery_inbox
from mso.features.indexer_autopilot import settings
from mso.features.indexer_definitions import api as definitions_api
from mso.features.indexer_definitions import updater
from mso.features.indexers import registry
from mso.features.scoring import dimensions as D
from mso.features.scoring import engine as scoring

# Mislukt = geen antwoord of een fout; 'empty' (geen resultaten) en 'category_error' (vraaggebonden) tellen niet.
_HEALTH = """
WITH o AS (
    SELECT subject, ts, ts > now() - make_interval(hours => %(w)s) AS recent,
           (value = 0 AND coalesce(labels->>'status', '') NOT IN ('ok', 'empty', 'category_error')) AS fail
    FROM observations
    WHERE subject = ANY(%(s)s::text[]) AND metric IN ('search.ok', 'health.ok') AND value IS NOT NULL
      AND ts > now() - make_interval(hours => %(l)s)),
ok AS (SELECT subject, max(ts) AS last_ok FROM o WHERE NOT fail GROUP BY subject)
SELECT o.subject, count(*) FILTER (WHERE o.recent) AS n, count(*) FILTER (WHERE o.recent AND o.fail) AS failures,
       min(o.ts) FILTER (WHERE o.fail AND (ok.last_ok IS NULL OR o.ts > ok.last_ok)) AS failing_since
FROM o LEFT JOIN ok ON ok.subject = o.subject GROUP BY o.subject
"""


class LivePorts:
    def indexers(self) -> list[dict[str, Any]]:
        cfg, db = settings.load(), get_db()
        rows = registry.list_rows()
        ids = [registry.source_id(r) for r in rows]
        # de reeks mislukkingen moet verder terug kunnen reiken dan de drempel voor permanente uitval
        lookback = max(int(cfg["window_h"]), 2 * int(cfg["permanent_after_h"]))
        health = {r["subject"]: r for r in db.fetchall(_HEALTH, {"s": ids, "w": int(cfg["window_h"]), "l": lookback})}
        used = {r["source_id"]: int(r["queries"]) for r in db.fetchall(
            "SELECT source_id, queries FROM indexer_usage WHERE source_id = ANY(%s::text[]) AND day = CURRENT_DATE",
            (ids,))}
        scores = {i["source_id"]: i["scores"][D.TOTAL] for i in scoring.compute()["items"]}
        out = []
        for row, sid in zip(rows, ids, strict=True):
            score = scores.get(sid) or {}
            h = health.get(sid) or {}
            out.append({
                "slug": row["slug"], "label": row["label"], "protocol": registry.protocol_of(row),
                "enabled": bool(row["enabled"]),
                "health": {"n": int(h.get("n") or 0), "failures": int(h.get("failures") or 0),
                           "failing_since": h.get("failing_since")},
                "quota": {"used": used.get(sid, 0), "limit": int(row["daily_quota"] or 0)},
                "score": score.get("score"), "unsafe": _unsafe(score, int(cfg["unsafe_max_pct"])),
                "overlap_key": workflow._host(row["url"]),
            })
        return out

    def set_enabled(self, slug: str, enabled: bool) -> None:
        if registry.get_row(slug) is None:
            raise LookupError(f"indexer {slug} bestaat niet meer")
        registry.save({"enabled": enabled}, slug=slug)

    def probe(self, slug: str) -> bool:
        row = registry.get_row(slug)
        return row is not None and bool(registry.test(row).get("ok"))

    def candidates(self) -> list[dict[str, Any]]:
        pref = sr.get("indexers.onboarding_preference")
        return [{"id": e["id"], "label": e["label"], "access_class": e["access_class"],
                 "approved": bool(e["approved"]), "owner_disabled": bool(e["owner_disabled"]),
                 "ready": bool(e["direct_slug"]) and workflow._assess(e) == "promote"
                 and workflow._may_promote(e, pref)}
                for e in catalog.entries(lifecycle="proef")]

    def activate(self, catalog_id: str, actor: str) -> None:
        entry = catalog.entry(catalog_id)
        if entry is None or entry["access_class"] == "K8":  # tweede slot naast de planner en de ontdekking zelf
            raise PermissionError("geblokkeerde of onbekende bron wordt nooit geactiveerd")
        workflow.activate(catalog_id, actor)

    def deactivate(self, catalog_id: str, actor: str, reason: str) -> None:
        workflow.disable(catalog_id, actor, reason)

    def stale_definitions(self) -> list[dict[str, Any]]:
        manager = updater.MANAGER
        return [{"id": r["id"], "redenen": why} for r in manager.store.all() if (why := manager.stale(r))]

    def trigger_definition_update(self, actor: str) -> None:
        job = definitions_api.JOB
        jobs.enqueue(job, {}, idempotency_key=f"{job}:autopilot:{int(time.time()) // 3600}", max_attempts=1,
                     created_by=actor)

    def discovery_inbox(self) -> list[dict[str, Any]]:
        return [{**item, "catalog_id": g["catalog_id"], "label": g["label"], "access_class": g["access_class"]}
                for g in discovery_inbox.waiting()["groups"] for item in g["items"]]

    def choose(self, catalog_id: str, actor: str) -> None:
        workflow.choose(catalog_id, actor)

    def set_secret(self, catalog_id: str, value: str, actor: str) -> None:
        workflow.set_secret(catalog_id, value, actor)

    def reactivate(self, catalog_id: str, actor: str) -> None:
        workflow.reactivate(catalog_id, actor)


def _unsafe(score: dict[str, Any], max_pct: int) -> str | None:
    """Reden als het gemeten aandeel verdachte resultaten (S5-dimensie ``suspicious``) boven de grens ligt."""
    dim = next((d for d in score.get("dimensions") or [] if d["key"] == "suspicious"), None)
    if dim is None or not dim["sufficient"] or dim["raw"] is None:
        return None
    bad = round((1 - dim["raw"]) * 100)
    return f"{bad} % verdachte resultaten (grens {max_pct} %)" if bad >= max_pct else None
