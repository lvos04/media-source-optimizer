"""Volledige terugval (architectuur §11.2): de stappen in omgekeerde volgorde, alleen wat MSO zelf deed. Voor wat
de eigenaar in MediaGuard en Prowlarr deed komt een precieze instructie, met een alleen-lezen controle erbij.

Indexers die al vóór de migratie bestonden worden nooit aangeraakt. Prowlarr wordt nooit gewijzigd."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from mso import settings_registry as sr
from mso.db import Database, get_db
from mso.features.indexers import prowlarr_sync, registry
from mso.features.newznab_server import keys
from mso.features.prowlarr_migration import inventory, steps
from mso.features.prowlarr_migration.inventory import ProwlarrUnavailable
from mso.vault import get_vault


def full(run_id: int, actor: str, *, reason: str, keep_indexers: bool = False,
         db: Database | None = None) -> dict[str, Any]:
    """Zet MSO terug naar de inrichting van vóór de migratie. Opnieuw uit te voeren na een onderbreking: elke
    handeling kijkt eerst naar de huidige stand."""
    db = db or get_db()
    run = steps.get(run_id, db)
    if run["status"] == "teruggedraaid":
        raise HTTPException(409, detail="Deze migratie is al teruggedraaid")
    effects, snapshot, done, owner = run["effects"], run["snapshot"], [], []

    if effects.get("connector_was_enabled"):  # stap 13
        db.execute("UPDATE connectors SET enabled=true, updated_at=now() WHERE id=%s", (prowlarr_sync.PROWLARR_ID,))
        done.append("Prowlarr-koppeling weer ingeschakeld")
    if snapshot and bool(sr.get(steps.PROWLARR_SOURCE)) != snapshot["search_prowlarr_enabled"]:  # stap 11
        sr.put({steps.PROWLARR_SOURCE: snapshot["search_prowlarr_enabled"]}, actor, db)
        done.append("Instelling 'Zoeken via Prowlarr' teruggezet")
    if run["step"] >= 11:
        owner.append("Stond MSO als indexer in Prowlarr en heb je die registratie teruggedraaid? Stel haar dan "
                     "opnieuw voor via het bestaande scherm met de Prowlarr-registratie.")
    if run["step"] >= 10:  # stap 10: handeling van de eigenaar, alleen-lezen nagekeken
        try:
            syncing = inventory.syncing_applications(steps.reader(run))
            owner.append("Prowlarr synchroniseert weer naar Sonarr/Radarr: " + ", ".join(syncing) if syncing else
                         "Zet in Prowlarr (Settings → Apps) de synchronisatie van je applications zelf weer aan.")
        except ProwlarrUnavailable:
            owner.append("Zet in Prowlarr (Settings → Apps) de synchronisatie van je applications zelf weer aan; "
                         "MSO kon dat niet nalezen.")
    if effects.get("consumer_id") is not None:  # stap 9
        if keys.delete(effects["consumer_id"]):
            done.append("Afnemer van de feeds ingetrokken")
        owner.append("Zet MediaGuard zelf terug naar de vorige indexerstand en haal de twee MSO-regels daar weg.")
    created = set(effects.get("created", []))
    for slug in effects.get("activated", []):  # stap 8
        if slug in created and registry.get_row(slug) is not None:
            registry.save({"enabled": False}, slug=slug)
    for slug in sorted(created):  # stap 5 (en de sleutels van stap 4)
        if slug in snapshot.get("direct_indexers", {}) or registry.get_row(slug) is None:
            continue  # bestond al vóór de migratie: nooit aanraken
        if keep_indexers:
            done.append(f"Indexer {slug} uitgezet (bewaard)")
        else:
            registry.delete(slug)  # wist ook de sleutel uit de kluis
            done.append(f"Indexer {slug} en zijn sleutel verwijderd")
    get_vault().set(inventory.vault_name(run["id"]), None)  # tijdelijke verbinding met Prowlarr gesloten
    done.append("Tijdelijke verbinding met Prowlarr gesloten en sleutel gewist")
    if snapshot.get("backup_id") is not None:
        owner.append(f"Back-up {snapshot['backup_id']} van vóór de migratie blijft beschikbaar als uiterste middel.")
    result = {"reden": reason, "teruggezet": done, "voor_de_eigenaar": owner, "prowlarr_gewijzigd": False}
    row = steps.persist(db, run, actor, step=0, title="Terugval naar de oorspronkelijke inrichting", result=result,
                        undo="—", action="prowlarr_migration.rollback", status="teruggedraaid",
                        finished_at=datetime.now(UTC))
    return {"result": result, "run": steps.view(row)}
