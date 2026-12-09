"""Zuiver beleid van het indexeronderhoud: geen database, geen netwerk, geen klok van zichzelf."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# Risicoklasse per handeling (architectuur §12). Betaald activeren krijgt in de planner ``toestemming_nodig``.
RISK = {
    "ontzien": "automatisch_veilig",
    "uitschakelen": "automatisch_veilig",
    "heractiveren": "automatisch_veilig",
    "prioriteit": "automatisch_veilig",
    "activeren": "automatisch_veilig",
    "definitie_bijwerken": "automatisch_veilig",
    "blokkeren": "automatisch_veilig",
    "overlap": "advies",
}
FREE_CLASSES = frozenset({"K1", "K2", "K3", "K7"})


def activation_risk(candidate: dict[str, Any] | None) -> str | None:
    """Risicoklasse voor het activeren van een ontdekte bron, of None als MSO dat nooit doet.

    K1 zonder keuze; K2, K3 en K7 pas na de keuze van de eigenaar (§12); betaald (K4) alleen na die keuze én een
    akkoord per handeling; K5, K6, K8 en alles wat onbekend is nooit."""
    if candidate is None or candidate.get("owner_disabled"):
        return None
    cls, approved = candidate.get("access_class"), bool(candidate.get("approved"))
    if cls == "K1" or (cls in FREE_CLASSES and approved):
        return "automatisch_veilig"
    return "toestemming_nodig" if cls == "K4" and approved else None


def effective_mode(mode: str, *, read_only: bool, stopped: bool, master: bool) -> str:
    """De modus die werkelijk geldt: alleen-lezen wint altijd; zonder hoofdschakelaar hooguit advies; bij een pauze
    of noodrem voert MSO niets zelf uit (voorstellen lopen door)."""
    if read_only or mode == "alleen_lezen":
        return "alleen_lezen"
    if not master or mode == "advies":
        return "advies"
    if mode == "automatisch_veilig" and stopped:
        return "advies"
    return mode


def disposition(risk: str, mode: str) -> str:
    """``waargenomen`` | ``advies`` | ``wacht_op_toestemming`` | ``uitvoeren`` voor één beslissing."""
    if mode == "alleen_lezen":
        return "waargenomen"
    if mode == "advies" or risk == "advies":
        return "advies"
    if mode == "toestemming_nodig" or risk == "toestemming_nodig":
        return "wacht_op_toestemming"
    return "uitvoeren"


def classify(health: dict[str, Any], cfg: dict[str, Any], now: datetime) -> str:
    """``onvoldoende_data`` | ``gezond`` | ``tijdelijk`` | ``permanent``.

    Permanent is alleen een hoge foutratio met een ononderbroken reeks mislukkingen (``failing_since``) die langer
    duurt dan ``permanent_after_h``; één goed antwoord breekt de reeks en maakt het weer hooguit tijdelijk."""
    n, failures = int(health.get("n") or 0), int(health.get("failures") or 0)
    if n < int(cfg["min_samples"]):
        return "onvoldoende_data"
    if failures * 100 < int(cfg["transient_ratio_pct"]) * n:
        return "gezond"
    since = health.get("failing_since")
    if since is not None and now - since >= timedelta(hours=int(cfg["permanent_after_h"])):
        return "permanent"
    return "tijdelijk"


def quota_pressure(quota: dict[str, Any] | None, cfg: dict[str, Any]) -> bool:
    limit = int((quota or {}).get("limit") or 0)
    return limit > 0 and int((quota or {}).get("used") or 0) * 100 >= int(cfg["quota_guard_pct"]) * limit


def flap_guard(st: dict[str, Any], cfg: dict[str, Any], now: datetime) -> str | None:
    """Reden waarom deze bron nu niet opnieuw gewijzigd mag worden, of None."""
    last = st.get("last_change_at")
    if last is not None and now - last < timedelta(minutes=int(cfg["cooldown_min"])):
        return "afkoeling na de vorige wijziging"
    start = now - timedelta(hours=int(cfg["window_h"]))
    recent = [c for c in st.get("changes") or [] if datetime.fromisoformat(c) >= start]
    if len(recent) >= int(cfg["max_changes_per_window"]):
        return "maximum aantal wijzigingen in het venster bereikt"
    return None


def rate(health: dict[str, Any]) -> float | None:
    n = int(health.get("n") or 0)
    return None if n <= 0 else 1 - int(health.get("failures") or 0) / n


def experiment_verdict(baseline: dict[str, Any], current: dict[str, Any], cfg: dict[str, Any]) -> str:
    """``onvoldoende_data`` | ``slechter`` | ``behouden``: slechter is een relatieve daling van het slagingsaandeel
    van minstens ``experiment_min_drop_pct`` tegenover de basislijn."""
    before, after = rate(baseline), rate(current)
    if before is None or after is None or min(int(baseline["n"]), int(current["n"])) < int(cfg["min_samples"]):
        return "onvoldoende_data"
    return "slechter" if before > 0 and (before - after) / before * 100 >= int(cfg["experiment_min_drop_pct"]) \
        else "behouden"
