"""Gecontroleerde proefperiode (A §6.4). Zuivere functies; de opslag van besluiten staat in ``engine.py``.

Een bron in proef wordt gerangschikt op de schatting in plaats van op de ondergrens: weinig historie levert dus
geen strafscore op. De proef begrenst in plaats daarvan het verkeer (``budget``).
"""

from __future__ import annotations

from typing import Any

ESTABLISHED = "gevestigd"  # bestond al voordat de scoring begon: geen proef
TRIAL = "proef"
EXTENDED = "verlengd"
PROMOTED = "gepromoveerd"
REJECTED = "afgewezen"
FINAL = (PROMOTED, REJECTED)
IN_TRIAL = (TRIAL, EXTENDED)


def _pct(x: float) -> str:
    return f"{round(x * 100)} %"


def evaluate(*, age_days: float, searches: int, availability: float | None, relevance: float | None,
             clean: float | None, blocked: bool, cfg: dict[str, Any]) -> dict[str, Any]:
    """Stand van de proef. ``availability``, ``relevance`` en ``clean`` zijn ondergrenzen (None = niet gemeten)."""
    min_days, min_n = int(cfg["trial_min_days"]), int(cfg["trial_min_searches"])
    facts = {"age_days": round(age_days, 1), "searches": searches, "min_days": min_days, "min_searches": min_n,
             "availability_lower": availability, "relevance_lower": relevance, "clean_lower": clean}
    if age_days < min_days or searches < min_n:
        return {"status": TRIAL, **facts, "reason":
                f"In proef: {int(age_days)} van minstens {min_days} dagen en {searches} van minstens {min_n} "
                "zoekvragen. Gebrek aan historie verlaagt de score niet."}
    if blocked:
        return {"status": TRIAL, **facts, "reason":
                "Blijft in proef: de bron staat op dit moment in de wachtstand na fouten of in quarantaine en "
                "promoveert daarom niet."}
    failed = []
    for label, value, need in (("uptime", availability, float(cfg["trial_min_availability"])),
                               ("relevantie", relevance, float(cfg["trial_min_relevance"])),
                               ("verdachte resultaten", clean, float(cfg["trial_min_clean"]))):
        if value is None:
            if label != "verdachte resultaten":  # zonder meldingen of grabs valt daar niets te verwijten
                failed.append(f"{label} is niet gemeten")
        elif value < need:
            failed.append(f"ondergrens {label} {_pct(value)} ligt onder de drempel {_pct(need)}")
    if not failed:
        return {"status": PROMOTED, **facts, "reason":
                f"Proef doorstaan na {int(age_days)} dagen en {searches} zoekvragen: uptime, relevantie en "
                "verdachte resultaten voldoen aan de drempels."}
    why = "; ".join(failed)
    if age_days < 2 * min_days:
        return {"status": EXTENDED, **facts, "reason": f"Proef één keer verlengd tot dag {2 * min_days}: {why}."}
    return {"status": REJECTED, **facts, "reason": f"Afgewezen na de verlengde proef: {why}."}


def budget(total_today: int, trial_today: int, cfg: dict[str, Any]) -> int:
    """Hoeveel zoekvragen proefbronnen vandaag nog mogen krijgen: hooguit het percentage én het dagmaximum."""
    allowed = min(int(cfg["trial_max_per_day"]), total_today * int(cfg["trial_traffic_pct"]) // 100)
    return max(0, allowed - trial_today)


def pick(candidates: list[dict[str, Any]]) -> str | None:
    """Verkenning: de proefbron met het breedste interval (meeste te leren). Niets gemeten telt als breedst."""
    def width(c: dict[str, Any]) -> float:
        if c.get("estimate") is None or c.get("lower") is None:
            return 1.0
        return float(c["estimate"]) - float(c["lower"])

    ranked = sorted(candidates, key=lambda c: (-width(c), c["source_id"]))
    return ranked[0]["source_id"] if ranked else None
