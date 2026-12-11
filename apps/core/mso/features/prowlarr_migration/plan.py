"""Koppelen en overdraagbaarheid (stap 3 en 4): per Prowlarr-indexer de native tegenhanger, de toegangsklasse, wat
wél en niet wordt overgenomen, en de preview die de eigenaar te zien krijgt vóór er iets wordt aangemaakt."""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

from mso.db import Database
from mso.features.discovery import catalog
from mso.features.indexers import registry
from mso.security import UnsafeTarget
from mso.vault import get_vault

DIRECT_KINDS = {"newznab": "newznab", "torznab": "torznab"}
# Veelvoorkomende definitienamen in Prowlarr (zonder leestekens) → id in de catalogus van MSO. Alleen namen; er wordt
# niets uit die definities overgenomen.
CATALOG_ALIASES = {"nyaasi": "nyaa-si", "nyaa": "nyaa-si", "torrentscsv": "torrents-csv", "eztv": "eztv",
                   "yts": "yts", "ytsmx": "yts", "subsplease": "subsplease", "animetosho": "animetosho"}
GUIDE_APPLICATIONS = [
    "Open Prowlarr en ga naar Settings → Apps.",
    "Open elke application (Sonarr/Radarr) en zet 'Sync Level' op 'Disabled', of verwijder de application zelf.",
    "Sla op. Prowlarr stuurt daarna geen indexers meer naar Sonarr/Radarr; MSO wijzigt hier zelf niets aan.",
    "Indexers die in Sonarr/Radarr op '(Prowlarr)' eindigen blijven staan tot je ze daar zelf verwijdert.",
    "Voer de stap in MSO opnieuw uit: MSO leest alleen na of de synchronisatie uit staat.",
]
NOTES = {
    "geheimen": "MSO neemt geen sleutels, cookies of wachtwoorden uit Prowlarr over. Voer per indexer je eigen "
                "sleutel in; die staat alleen in de kluis van MSO.",
    "download_clients": "Downloadclients worden niet overgenomen: MSO gebruikt zijn eigen koppelingen met SABnzbd "
                        "en qBittorrent en MediaGuard richt de downloadclients van Sonarr/Radarr in.",
    "proxies": "Indexerproxy's worden niet overgenomen (pariteit F-34). Een challenge-oplosser wordt nooit "
               "ondersteund (F-35).",
    "applications": "MSO bouwt geen app-sync (pariteit F-30): alleen MediaGuard schrijft in Sonarr/Radarr. Zolang "
                    "een application in Prowlarr synchroniseert, staan dezelfde bronnen dubbel in Sonarr/Radarr.",
    "prowlarr": "Prowlarr wordt door MSO nooit verwijderd, gestopt of leeggemaakt.",
}


def _access_class(item: dict[str, Any]) -> str:
    """Bij twijfel de strengste klasse die de overstap nog toelaat (architectuur §5.2)."""
    try:
        if not ipaddress.ip_address(urlsplit(item["url"]).hostname or "").is_global:
            return "K7"
    except ValueError:
        pass
    if item["privacy"] == "public" and not item["auth_fields"]:
        return "K1"
    if item["privacy"] == "semiprivate":
        return "K2"
    return "K6" if item["protocol"] == "torrent" else "K4"


def _deviations(item: dict[str, Any]) -> list[str]:
    s, out = item["settings"], []
    if item["priority"] != 25:
        out.append(f"Prioriteit {item['priority']} wordt niet overgenomen: MSO rangschikt op gemeten score (F-14).")
    if any(k in s for k in ("minimumSeeders", "seedRatio", "seedTime")):
        out.append("Minimum seeders en seedinstellingen per indexer worden niet overgenomen: dat regelt het "
                   "torrentbeleid van MSO (F-17).")
    if s.get("grabLimit"):
        out.append("De ophaallimiet wordt niet apart overgenomen (F-15).")
    if s.get("queryLimit") and s.get("limitsUnit"):
        out.append("De zoeklimiet per uur wordt niet overgenomen; MSO kent een dagquotum.")
    if item["proxy"]:
        out.append(f"Proxy '{item['proxy']}' wordt niet overgenomen (F-34).")
    if [t for t in item["tags"] if t not in ("anime", "normal")]:
        out.append("Vrije tags vervallen; alleen het bereik anime/normaal blijft (F-33).")
    return out


def _catalog_match(db: Database, item: dict[str, Any]) -> dict[str, Any] | None:
    slug = registry.slugify(item["definition"] or item["name"])
    alias = CATALOG_ALIASES.get(re.sub(r"[^a-z0-9]", "", (item["definition"] or item["name"]).lower()), slug)
    return db.fetchone(
        "SELECT id, adapter, protocol, url, api_path, access, access_class, class_reason FROM indexer_catalog "
        "WHERE present AND (id = %s OR id = %s OR lower(label) = lower(%s)) ORDER BY id = %s DESC, id LIMIT 1",
        (alias, slug, item["name"], alias))


def _decide(db: Database, item: dict[str, Any]) -> dict[str, Any]:
    """``overdraagbaar`` ja/nee met reden; bij ja ook soort, adres en toegangsklasse."""
    def no(mapping: str, reason: str, access_class: str | None = None) -> dict[str, Any]:
        return {"overdraagbaar": False, "mapping": mapping, "reden": reason, "access_class": access_class}

    if item["is_mso"]:
        return no("eigen_registratie", "Dit is de eigen feed van MSO in Prowlarr; die wordt niet gemigreerd.")
    if item["captcha"]:
        return no("geweigerd", "Vereist een CAPTCHA of challenge-oplosser. MSO omzeilt die nooit (klasse K8).", "K8")
    if item["library_relevant"] is False:
        return no("blijft_achter", item["relevance_reason"] or "Geen series of films.")
    if item["url_had_secret"]:
        return no("blijft_achter", "Het adres in Prowlarr bevat een geheim; voeg deze indexer zelf toe in MSO.")
    kind, url, api_path, access_class = DIRECT_KINDS.get(item["implementation"].lower()), item["url"], \
        item["api_path"], None
    setup: dict[str, Any] = {}
    if kind is None:
        match = _catalog_match(db, item)
        if match is None:
            return no("blijft_achter", "Geen native tegenhanger: geen generieke Newznab/Torznab-indexer en niet in "
                                       "een vertrouwde catalogus.")
        if match["access_class"] == "K8":
            return no("geweigerd", f"Geblokkeerd in de catalogus (K8): {match['class_reason']}", "K8")
        if match["protocol"] != item["protocol"]:
            return no("blijft_achter", "De catalogusregel met deze naam hoort bij een ander protocol.")
        kind, url, api_path, access_class = catalog.kind_for(match), match["url"], match["api_path"], \
            match["access_class"]
        # ``mapping`` is in het plan al de soort koppeling (direct, geweigerd, ...): de veldtoewijzing heet hier anders
        setup = {"adapter": match["adapter"], **{"veldtoewijzing" if k == "mapping" else k: v
                                                 for k, v in catalog.setup_of(match).items()}}
    if not url:
        return no("blijft_achter", "Prowlarr geeft geen bruikbaar adres voor deze indexer.")
    try:
        url = registry.validate_url(url)
    except UnsafeTarget as exc:
        return no("blijft_achter", f"Adres geweigerd door de veiligheidscontrole: {exc}")
    return {"overdraagbaar": True, "mapping": "direct", "reden": "Native tegenhanger beschikbaar.", "kind": kind,
            "url": url, "api_path": api_path, "access_class": access_class or _access_class({**item, "url": url}),
            **setup}


def build(inventory: dict[str, Any], db: Database) -> list[dict[str, Any]]:
    taken = {r["slug"]: r for r in registry.list_rows()}
    out: list[dict[str, Any]] = []
    for item in inventory.get("indexers", []):
        entry = {k: item[k] for k in ("prowlarr_id", "name", "implementation", "protocol", "privacy", "enabled",
                                      "priority", "scopes", "tags", "auth_fields")}
        entry.update(_decide(db, item), afwijkend=_deviations(item), slug=None, bestond_al=False)
        if entry["overdraagbaar"]:
            same = next((r for r in taken.values() if r.get("url") == entry["url"]), None)
            slug = same["slug"] if same else registry.slugify(item["name"])
            if same is None and slug in taken:
                slug = f"{slug[:32]}-p{item['prowlarr_id']}"[:40]
            # ``bestond_al``: niet door deze migratie gemaakt en dus nooit door de terugval aangeraakt.
            entry.update(slug=slug, bestond_al=bool(same and "kind" in same),
                         needs_key=bool(item["auth_fields"]), private=item["privacy"] == "private",
                         daily_quota=int(item["settings"].get("queryLimit") or 0)
                         if not item["settings"].get("limitsUnit") else 0)
            taken.setdefault(slug, {"slug": slug, "url": entry["url"]})
        out.append(entry)
    return out


def with_keys(plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Het plan met per indexer alleen de stand van de sleutel (``ingesteld``/``leeg``), nooit de waarde."""
    vault = get_vault()
    return [{**p, "sleutel": vault.status(registry.vault_name(p["slug"])) if p["slug"] else None} for p in plan]


def waiting(plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wat alleen de eigenaar kan doen: per indexer zonder sleutel één regel (stap 4)."""
    return [{"prowlarr_id": p["prowlarr_id"], "name": p["name"], "slug": p["slug"],
             "vraag": "Voer zelf de sleutel van deze indexer in.",
             "waarom": "Prowlarr geeft sleutels niet vrij en MSO neemt ze niet over.",
             "als_je_niets_doet": "De indexer blijft in proef en doet niet mee na de overstap."}
            for p in with_keys(plan) if p["overdraagbaar"] and p.get("needs_key") and p["sleutel"] == "leeg"]


def preview(inventory: dict[str, Any], plan: list[dict[str, Any]]) -> dict[str, Any]:
    plan = with_keys(plan)
    syncing = [a for a in inventory.get("applications", []) if a["sync_level"].lower() != "disabled"]
    return {
        "overdraagbaar": [p for p in plan if p["overdraagbaar"]],
        "niet_overdraagbaar": [p for p in plan if not p["overdraagbaar"]],
        "wacht_op_jou": waiting(plan),
        "applicaties": {"items": inventory.get("applications", []), "uitleg": NOTES["applications"],
                        "waarschuwing_dubbele_sync": bool(syncing), "handleiding": GUIDE_APPLICATIONS},
        "download_clients": {"items": inventory.get("download_clients", []), "uitleg": NOTES["download_clients"]},
        "proxies": {"items": inventory.get("proxies", []), "uitleg": NOTES["proxies"]},
        "tags": inventory.get("tags", []),
        "niet_gelezen": inventory.get("niet_beschikbaar", []),
        "geheimen": NOTES["geheimen"],
        "prowlarr": NOTES["prowlarr"],
    }
