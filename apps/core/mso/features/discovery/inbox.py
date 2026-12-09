"""Inbox-items voor handelingen die alleen de eigenaar kan doen (architectuur §5.5).

De items zijn gegevens in ``discovery_inbox``; het tonen in "Wacht op jou" volgt in golf 2. MSO opent geen
registratieformulier, vult niets in, betaalt niets en aanvaardt geen voorwaarden.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection

from mso.db import Database, get_db

NOT_MEASURED = "Nog niet gemeten; na de proefperiode is bekend wat deze bron toevoegt."

# soort → (titel, wat er gevraagd wordt, waarom, wat er gebeurt als je niets doet)
KINDS: dict[str, tuple[str, str, str, str]] = {
    "account_nodig": (
        "Account nodig voor {label}",
        "Maak zelf een account aan en plak hier de sleutel.",
        "Deze bron is gratis maar werkt alleen met een eigen account; MSO maakt nooit een account voor je aan.",
        "De bron blijft een voorstel en wordt niet gebruikt."),
    "sleutel_verlopen": (
        "Sleutel of cookie van {label} werkt niet meer",
        "Voer een nieuwe sleutel in.",
        "De bron weigert de opgeslagen sleutel.",
        "De bron blijft uit voor zoekvragen."),
    "betaling_overwegen": (
        "Betaalde bron {label} overwegen",
        "Beslis zelf of je deze betaalde bron wilt afsluiten; MSO sluit nooit iets af en zegt nooit iets op.",
        "Met alleen gratis bronnen blijft er een aantoonbaar gat.",
        "Er verandert niets; het gat blijft bestaan."),
    "voorwaarden": (
        "Voorwaarden van {label} beoordelen",
        "Lees de voorwaarden van de bron en geef zelf aan of je akkoord bent.",
        "De bron vraagt een akkoord met voorwaarden; dat geeft MSO nooit namens jou.",
        "De bron wordt niet gebruikt."),
    "keuze_nodig": (
        "Bron {label} toevoegen?",
        "Kies of MSO deze bron mag beproeven.",
        "Voor deze bron beslis je zelf (jouw voorkeur of de aard van de bron).",
        "De bron blijft een voorstel."),
    "quarantaine_beoordelen": (
        "Bron {label} staat in quarantaine",
        "Beoordeel of de bron terug mag; alleen een beheerder kan dat.",
        "De bron is uitgezet na een veiligheids- of beleidsbezwaar.",
        "De bron blijft uit."),
    "challenge_gevraagd": (
        "Bron {label} vraagt een challenge",
        "Je hoeft niets te doen; controleer hooguit zelf of de bron nog bruikbaar is.",
        "De bron vraagt een CAPTCHA of vergelijkbare controle. Dat lost MSO nooit op en omzeilt het ook niet.",
        "De bron blijft uit."),
}


def open_item(conn: Connection[Any], catalog_id: str, kind: str, label: str, *, why: str | None = None,
              yields: str = NOT_MEASURED) -> bool:
    """Idempotent: per indexer en soort hooguit één open item. True als er een nieuw item kwam."""
    title, ask, default_why, if_ignored = KINDS[kind]
    row = conn.execute(
        "INSERT INTO discovery_inbox(catalog_id,kind,title,ask,why,yields,if_ignored) VALUES (%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (catalog_id, kind) WHERE status = 'open' DO NOTHING RETURNING id",
        (catalog_id, kind, title.format(label=label), ask, why or default_why, yields, if_ignored)).fetchone()
    return row is not None


def close_items(conn: Connection[Any], catalog_id: str, kinds: tuple[str, ...] | None = None, *,
                status: str = "vervallen", actor: str | None = None) -> int:
    """Sluit open items van één indexer (alle soorten of alleen ``kinds``)."""
    return conn.execute(
        "UPDATE discovery_inbox SET status=%s, decided_by=%s, updated_at=now() WHERE catalog_id=%s "
        "AND status='open' AND (%s::text[] IS NULL OR kind = ANY(%s::text[]))",
        (status, actor, catalog_id, list(kinds) if kinds else None, list(kinds) if kinds else None)).rowcount


def waiting(db: Database | None = None) -> dict[str, Any]:
    """Open items, gebundeld per indexer; ``count`` = aantal beslissingen."""
    rows = (db or get_db()).fetchall(
        "SELECT i.id, i.catalog_id, i.kind, i.title, i.ask, i.why, i.yields, i.if_ignored, i.created_at, "
        "c.label, c.access_class FROM discovery_inbox i LEFT JOIN indexer_catalog c ON c.id = i.catalog_id "
        "WHERE i.status='open' ORDER BY i.created_at, i.id")
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        group = groups.setdefault(r["catalog_id"], {
            "catalog_id": r["catalog_id"], "label": r["label"] or r["catalog_id"],
            "access_class": r["access_class"], "items": []})
        group["items"].append({k: r[k] for k in ("id", "kind", "title", "ask", "why", "yields", "if_ignored",
                                                 "created_at")})
    return {"count": len(rows), "groups": list(groups.values())}
