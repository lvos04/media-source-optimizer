"""Het MSO-deel van het ``RecoveryResult``-contract (House TV V8): één genormaliseerd herstelresultaat per
herstelzoekopdracht.

| Status | Betekenis |
|---|---|
| ``found`` | minstens één kandidaat die aan alle eisen voldoet, uit de eerste keus aan bronnen |
| ``fallback_used`` | als ``found``, maar pas nadat de orchestrator alternatieve bronnen of het andere protocol vroeg |
| ``exhausted`` | er is gezocht, geen kandidaat voldoet |
| ``blocked`` | niet (bruikbaar) gezocht: vraag geweigerd, geen bron te bevragen of eisen van MediaGuard onleesbaar |

MSO levert alleen kandidaten. ``decision_owner`` is altijd ``mediaguard``: MediaGuard beslist over mediakwaliteit,
verzenden en importeren. Het resultaat bevat nooit een downloadadres, magnet, token of sleutel, en van een bron
alleen de naam, de uitslag en het aantal."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from mso.audit import audit
from mso.security import redact

CONTRACT = "recovery-result/1"
STATUSES = ("found", "fallback_used", "exhausted", "blocked")
DECISION_OWNER = "mediaguard"
MAX_CANDIDATES = 10
QUERIED = ("ok", "empty", "timeout", "error", "category_error", "auth_error")  # een verzoek ging echt naar de bron
_CANDIDATE_FIELDS = ("release_key", "protocol", "source_id", "size_bytes", "seeders", "age_days", "score")


@dataclass(frozen=True)
class RecoveryResult:
    media_ref: str
    status: str
    reason: str = ""
    candidates: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    audit_id: int | None = None
    decision_owner: str = DECISION_OWNER
    contract: str = CONTRACT

    def __post_init__(self) -> None:
        if self.status not in STATUSES or self.decision_owner != DECISION_OWNER:
            raise ValueError("ongeldig herstelresultaat")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _candidate(entry: dict[str, Any]) -> dict[str, Any]:
    out = {k: entry.get(k) for k in _CANDIDATE_FIELDS}
    out["title"] = redact(str(entry.get("title") or ""))
    out["also_from"] = [str(s) for s in entry.get("also_from") or []]
    return out


def build(res: dict[str, Any], audit_id: int | None = None) -> RecoveryResult:
    """Uit de uitkomst van ``candidates.find_candidates``. Zuiver: geen database, geen netwerk."""
    media_ref = str(res["media_ref"])
    search = res.get("search") or {}
    engine = search.get("engine") or {}
    sources = [{"source_id": s.get("source_id"), "status": s.get("status"), "count": int(s.get("count") or 0)}
               for s in search.get("sources") or []]
    queried = [s for s in sources if s["status"] in QUERIED]
    accepted = list(res.get("accepted") or [])
    engine_budget = engine.get("budget") or {}
    budget = {"profile": engine.get("profile"), "rounds": list(engine.get("rounds") or []),
              "requests": {"used": len(queried), "limit": (engine_budget.get("requests") or {}).get("limit")},
              "time_s": engine_budget.get("time_s") or {"used": None, "limit": None}}
    counts = {k: int(v) for k, v in (res.get("counts") or {}).items()}
    common: dict[str, Any] = {"counts": counts, "budget": budget, "sources": sources, "audit_id": audit_id}
    if engine.get("refused"):
        return RecoveryResult(media_ref, "blocked", redact(str(engine["refused"])), **common)
    if not queried:
        return RecoveryResult(media_ref, "blocked", "Geen enkele bron kon worden bevraagd", **common)
    if media_ref.startswith("mg:") and not (res.get("requirements") or {}).get("policy_verified"):
        return RecoveryResult(media_ref, "blocked", "De kwaliteitseisen van MediaGuard zijn niet leesbaar; zonder "
                              "die eisen levert MSO geen kandidaat", **common)
    if not accepted:
        return RecoveryResult(media_ref, "exhausted", f"Geen kandidaat voldoet aan alle eisen "
                              f"({counts.get('total', 0)} resultaten, {counts.get('rejected', 0)} afgewezen)", **common)
    return RecoveryResult(media_ref, "fallback_used" if engine.get("fallback_used") else "found",
                          candidates=[_candidate(e) for e in accepted[:MAX_CANDIDATES]], **common)


def record(res: dict[str, Any], actor: str) -> RecoveryResult:
    """Leg het herstelresultaat vast in het auditlog en geef het terug met dat audit-id."""
    draft = build(res)
    audit_id = audit(actor, "recovery.result", f"Herstelresultaat: {draft.status}", target=draft.media_ref,
                     detail={"status": draft.status, "reason": draft.reason, "counts": draft.counts,
                             "budget": draft.budget, "decision_owner": DECISION_OWNER})
    return build(res, audit_id)
