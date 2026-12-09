"""Zuivere berekeningen van de Free-first Cost Optimizer: geen database, geen netwerk, geen schrijfactie.

Invoer zijn bronnen (met het door de beheerder ingevulde maandbedrag) en waargenomen downloaduitkomsten. Elke
geslaagde download via een bron valt in precies één van drie bakken:

- ``absorbed``: dezelfde release is ook bij een andere, ingeschakelde bron gezien (overlap);
- ``lost_min``: de zoekactie legde vast welke bronnen de release hadden en dat was alleen deze (aantoonbaar uniek);
- ``unknown``: niet vastgelegd; telt mee in de bovengrens (``lost_max``) en dus in de onzekerheidsmarge.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from typing import Any

from mso.domain.release import parse_title
from mso.features.costs.imports import is_free_source

GB = 1024**3
RARE_AGE_YEARS = 20          # "ouder/moeilijk vindbaar": jaartal in de titel minstens zo oud
MIN_SAMPLE_DAYS = 14         # korter dan dit meetvenster: altijd onvoldoende_meetgegevens
UNIQUE_SHARE_PROTECTS = 0.10  # aantoonbaar uniek aandeel waarboven een betaalde bron beschermd is
MAX_UNKNOWN_SHARE = 0.20     # meer onbekend dan dit: een simulatie mag geen "geen verlies" concluderen
CATEGORIES = ("totaal", "4k", "anime", "zeldzaam")

NOOIT_OPZEGGEN = ("MSO zegt nooit een abonnement op en heeft daar geen koppeling voor; een simulatie zet niets uit. "
                  "Opzeggen doe je zelf, buiten MSO.")
PROVIDER_NOTE = ("Indexerkosten (het vinden van releases) staan los van Usenet-providerkosten (het downloaden van "
                 "artikelen). Een gratis indexer geeft geen gratis toegang tot een betaalde Usenet-provider.")


def ratio(n: float, d: float) -> float | None:
    return round(n / d, 4) if d else None


def eur(cents: float | None) -> float | None:
    return None if cents is None else round(cents / 100, 2)


def price(src: dict[str, Any]) -> tuple[str, int | None, str]:
    """(betaald|gratis|onbekend, centen per maand, herkomst). Een ontbrekende prijs is onbekend, nooit gratis."""
    if src.get("amount_cents") is not None:
        cents = int(src["amount_cents"])
        monthly = cents if src.get("billing_period") == "maand" else round(cents / 12)
        return ("betaald" if cents else "gratis"), monthly, "indexerkosten"
    billing = src.get("svc_billing")
    if billing in ("free", "monthly", "yearly") and not src.get("svc_missing") and src.get("svc_currency") == "EUR":
        cents = 0 if billing == "free" else int(src.get("svc_cents") or 0)
        return ("betaald" if cents else "gratis"), (cents if billing != "yearly" else round(cents / 12)), "kosten"
    if is_free_source(src["kind"], src.get("private")) or src["kind"] == "header_index":
        return "gratis", 0, "publieke of eigen bron"
    return "onbekend", None, "prijs niet ingevuld"


def categories_of(row: dict[str, Any], today: date) -> set[str]:
    p = parse_title(row.get("title") or "")
    cats = {"totaal"}
    if p.resolution == 2160:
        cats.add("4k")
    if (row.get("media_category") or "").endswith("anime"):
        cats.add("anime")
    if p.year and p.year <= today.year - RARE_AGE_YEARS:
        cats.add("zeldzaam")
    return cats


def _source_metrics(src: dict[str, Any], rows: list[dict[str, Any]], by_key: dict[str, set[str]],
                    sources: dict[str, dict[str, Any]], all_by_cat: Counter[str], *, period_days: int,
                    min_sample: int, min_days: int, today: date) -> dict[str, Any]:
    sid = src["id"]
    mine = [r for r in rows if r["source_id"] == sid and r["status"] in ("success", "failed")]
    succ = [r for r in mine if r["status"] == "success"]
    enabled = {k for k, s in sources.items() if s.get("enabled", True)}
    cats: dict[str, Counter[str]] = {c: Counter() for c in CATEGORIES}
    absorbed_by: Counter[str] = Counter()
    by_free = only_paid = 0
    paid_deps: set[str] = set()
    for r in succ:
        also = (r.get("meta") or {}).get("also_from")
        recorded = isinstance(also, list)
        others = (set(by_key.get(r.get("release_key") or "", ())) | (set(also) if recorded else set())) & enabled
        others.discard(sid)
        bucket = "absorbed" if others else "lost_min" if recorded else "unknown"
        for c in categories_of(r, today):
            cats[c]["downloads"] += 1
            cats[c][bucket] += 1
        absorbed_by.update(others)
        if any(sources[o]["paid"] == "gratis" for o in others):
            by_free += 1
        elif others:
            only_paid += 1
            paid_deps |= others

    n, total = len(succ), cats["totaal"]
    unique, unknown, overlap = total["lost_min"], total["unknown"], total["absorbed"]
    ts = [r["ts"] for r in mine if r.get("ts")]
    sample_days = (max(ts) - min(ts)).days + 1 if ts else 0
    sufficient = len(mine) >= min_sample and sample_days >= min_days
    gb = sum((r.get("downloaded_bytes") or r.get("size_bytes") or 0) for r in succ) / GB
    paid, monthly, basis = src["paid"], src["monthly_cents"], src["cost_basis"]
    period_cents = None if monthly is None else monthly * period_days / 30

    def per(d: float) -> float | None:
        return None if period_cents is None or not d else round(period_cents / 100 / d, 4)

    def contribution(c: str) -> dict[str, Any]:
        return {"downloads": cats[c]["downloads"], "unique_downloads": cats[c]["lost_min"],
                "unique_downloads_max": cats[c]["lost_min"] + cats[c]["unknown"],
                "share_of_all": ratio(cats[c]["downloads"], all_by_cat[c])}

    def overlapping(kind: str) -> list[dict[str, Any]]:
        return [{"source_id": o, "label": sources[o]["label"], "downloads": k}
                for o, k in absorbed_by.most_common() if (sources[o]["paid"] == "gratis") == (kind == "gratis")]

    unknown_share = ratio(unknown, n)
    if not sufficient:
        level, why = "hoog", (f"Te weinig meetgegevens: {len(mine)} afgeronde downloads over {sample_days} dag(en); "
                              f"nodig zijn er minstens {min_sample} over {min_days} dagen.")
    elif (unknown_share or 0) > MAX_UNKNOWN_SHARE:
        level, why = "middel", (f"Bij {unknown} van de {n} downloads is niet vastgelegd welke bronnen ze nog meer "
                                "hadden.")
    else:
        level, why = "laag", "Bij vrijwel elke download is vastgelegd welke bronnen de release hadden."
    return {
        "source_id": sid, "label": src["label"], "kind": src["kind"], "enabled": bool(src.get("enabled", True)),
        "paid": paid, "cost_kind": "indexer", "cost_basis": basis, "monthly_cents": monthly,
        "monthly_eur": eur(monthly), "yearly_eur": eur(None if monthly is None else monthly * 12),
        "billing_period": src.get("billing_period"), "period_start": src.get("period_start"),
        "downloads": len(mine), "successful_downloads": n, "sample_days": sample_days, "sufficient": sufficient,
        "data_status": "voldoende" if sufficient else "onvoldoende_meetgegevens",
        "uncertainty": {"level": level, "unknown_downloads": unknown, "unknown_share": unknown_share, "reason": why},
        # de tien metrieken van §13
        "unique_downloads": unique, "unique_downloads_max": unique + unknown, "unique_share": ratio(unique, n),
        "overlap_ratio": ratio(overlap, n), "overlapping_free": overlapping("gratis"),
        "overlapping_paid": overlapping("betaald"),
        "success_rate": ratio(n, len(mine)),
        "cost_per_download": per(n), "cost_per_unique_download": per(unique), "gb": round(gb, 3),
        "cost_per_gb": per(gb),
        "contribution_4k": contribution("4k"), "contribution_anime": contribution("anime"),
        "contribution_rare": contribution("zeldzaam"),
        "hypothetical_disable_impact": {
            "non_destructive": True,
            "method": "Terugblik op waargenomen downloads: lost_min is aantoonbaar uniek, lost_max telt ook de "
                      "downloads mee waarvan de andere bronnen niet zijn vastgelegd. Geen voorspelling.",
            "per_category": {c: {"downloads": k["downloads"], "absorbed": k["absorbed"], "lost_min": k["lost_min"],
                                 "lost_max": k["lost_min"] + k["unknown"],
                                 "lost_share_min": ratio(k["lost_min"], k["downloads"]),
                                 "lost_share_max": ratio(k["lost_min"] + k["unknown"], k["downloads"])}
                             for c, k in cats.items()},
            "absorbed_by": [{"source_id": o, "label": sources[o]["label"], "paid": sources[o]["paid"], "downloads": k}
                            for o, k in absorbed_by.most_common()],
            "absorbed_by_free": by_free, "absorbed_only_by_paid": only_paid,
        },
        "_absorbed_by": absorbed_by, "_paid_deps": paid_deps,
    }


def evaluate_simulation(m: dict[str, Any], days_run: int) -> dict[str, Any]:
    """Uitkomst van een schaduwsimulatie uit de metrieken van alleen het simulatievenster."""
    total = m["hypothetical_disable_impact"]["per_category"]["totaal"]
    if not m["sufficient"]:
        conclusion = "onvoldoende_meetgegevens"
    elif total["lost_min"] > 0:
        conclusion = "verlies_aangetoond"
    elif (m["uncertainty"]["unknown_share"] or 0) > MAX_UNKNOWN_SHARE:
        conclusion = "onvoldoende_meetgegevens"  # te veel downloads zonder vastgelegde andere bronnen
    else:
        conclusion = "geen_aantoonbaar_verlies"
    return {"conclusion": conclusion, "days_run": days_run, "sample_days": m["sample_days"],
            "downloads": m["downloads"], "successful_downloads": m["successful_downloads"],
            "uncertainty": m["uncertainty"], "impact": m["hypothetical_disable_impact"], "cancelled_anything": False}


def _verdict(m: dict[str, Any], sim: dict[str, Any] | None, covers_paid: int) -> tuple[str, list[str]]:
    why: list[str] = []
    rare = [c for c, key in (("4K", "contribution_4k"), ("anime", "contribution_anime"),
                             ("oudere of zeldzame media", "contribution_rare")) if m[key]["unique_downloads"]]
    concluded = (sim or {}).get("result", {}) or {}
    if m["paid"] == "onbekend":
        why.append("De prijs is niet ingevuld; kosten per download en besparing zijn daarom niet te berekenen.")
    if not m["sufficient"]:
        return "onvoldoende_meetgegevens", [*why, m["uncertainty"]["reason"],
                                            "Er volgt geen oordeel uit zo weinig data."]
    if m["paid"] == "gratis":
        if m["unique_downloads"] or covers_paid:
            return "gratis_aanvullende_dekking", [
                f"Gratis bron met {m['unique_downloads']} aantoonbaar unieke download(s); had {covers_paid} "
                "download(s) van betaalde indexers ook."]
        return "gratis_zonder_aantoonbare_bijdrage", ["Gratis bron zonder aantoonbaar eigen of aanvullende dekking."]
    if rare or (m["unique_share"] or 0) >= UNIQUE_SHARE_PROTECTS or concluded.get("conclusion") == "verlies_aangetoond":
        if rare:
            why.append(f"Levert aantoonbaar unieke downloads voor: {', '.join(rare)}.")
        why.append(f"{m['unique_downloads']} van de {m['successful_downloads']} geslaagde downloads waren alleen "
                   "via deze bron te vinden.")
        return "aantoonbare_unieke_waarde", why
    if sim and sim.get("status") == "gestopt" and concluded.get("conclusion") == "geen_aantoonbaar_verlies":
        return "mogelijk_overbodig", [*why, f"Een simulatie van {concluded.get('days_run')} dagen toonde geen verlies "
                                      "aan: elke download was ook bij een andere bron te vinden.",
                                      "Dit is een terugblik, geen garantie. " + NOOIT_OPZEGGEN]
    if sim and sim.get("status") == "loopt":
        return "simulatie_loopt", [*why, "Er loopt een simulatie; een oordeel volgt pas na het stoppen ervan."]
    return "simulatie_nodig", [*why, "Geen aantoonbaar unieke waarde in deze periode, maar zonder gecontroleerde "
                               "simulatie met voldoende meetgegevens noemt MSO een betaalde bron niet overbodig."]


def analyse(sources: list[dict[str, Any]], rows: list[dict[str, Any]], sims: dict[str, dict[str, Any]] | None = None,
            *, period_days: int, min_sample: int, min_days: int = MIN_SAMPLE_DAYS,
            today: date | None = None) -> list[dict[str, Any]]:
    """Per bron de metrieken van §13 plus een oordeel. ``sims``: per bron de laatste simulatie (of geen)."""
    today, sims = today or date.today(), sims or {}
    srcs: dict[str, dict[str, Any]] = {}
    for s in sources:
        paid, monthly, basis = price(s)
        srcs[s["id"]] = {**s, "paid": paid, "monthly_cents": monthly, "cost_basis": basis}
    rows = [r for r in rows if r.get("source_id") in srcs]
    by_key: dict[str, set[str]] = defaultdict(set)
    all_by_cat: Counter[str] = Counter()
    for r in rows:
        if r.get("release_key"):
            by_key[r["release_key"]].add(r["source_id"])
        if r["status"] == "success":
            all_by_cat.update(categories_of(r, today))
    items = [_source_metrics(s, rows, by_key, srcs, all_by_cat, period_days=period_days, min_sample=min_sample,
                             min_days=min_days, today=today) for s in srcs.values()]
    for m in items:
        m["covers_paid_downloads"] = sum(o["_absorbed_by"][m["source_id"]] for o in items if o["paid"] != "gratis")
        m["verdict"], m["explanation"] = _verdict(m, sims.get(m["source_id"]), m["covers_paid_downloads"])
    return items


def savings(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Mogelijke besparing met marge. ``expected`` telt alleen bronnen met een afgeronde simulatie zonder verlies
    waarvan de dekking niet leunt op een andere betaalde bron die zelf ook kandidaat is."""
    priced = [m for m in items if m["paid"] == "betaald" and m["monthly_cents"]]
    candidates = {m["source_id"] for m in priced if m["verdict"] in ("mogelijk_overbodig", "simulatie_nodig",
                                                                    "simulatie_loopt")}
    done = [m for m in priced if m["verdict"] == "mogelijk_overbodig"]
    sure = [m for m in done if not (m["_paid_deps"] & candidates)]
    firm = [m for m in sure if m["uncertainty"]["unknown_downloads"] == 0]
    upper = [m for m in priced if m["source_id"] in candidates]
    lo, mid, hi = (sum(m["monthly_cents"] for m in group) for group in (firm, sure, upper))
    basis = sure or upper
    notices = [f"{m['label']}: de dekking leunt op een andere betaalde bron die zelf ook kandidaat is; zeg ze niet "
               "tegelijk op." for m in done if m not in sure]
    return {
        "min_monthly_eur": eur(lo), "expected_monthly_eur": eur(mid), "max_monthly_eur": eur(hi),
        "min_yearly_eur": eur(lo * 12), "expected_yearly_eur": eur(mid * 12), "max_yearly_eur": eur(hi * 12),
        "confidence_level": ("hoog" if sure and len(firm) == len(sure) else "middel" if sure
                             else "laag" if upper else "onbekend"),
        "sample_days": min((m["sample_days"] for m in basis), default=0),
        "sources_expected": [m["source_id"] for m in sure], "sources_max": [m["source_id"] for m in upper],
        "notices": notices,
        "explanation": "Verwacht: betaalde indexers met een afgeronde simulatie zonder aangetoond verlies. Maximum: "
                       "ook de bronnen die nog een simulatie nodig hebben. Minimum: alleen waar bij elke download de "
                       "andere bronnen zijn vastgelegd. Geen garantie; indexerkosten, geen Usenet-providerkosten.",
    }


def public(m: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in m.items() if not k.startswith("_")}
