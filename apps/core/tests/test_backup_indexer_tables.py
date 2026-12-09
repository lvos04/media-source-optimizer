"""Back-up en herstel van de tabellen uit de migraties 0700-0770, tegen een echte PostgreSQL (geen echte NAS).

De dump bevat de hele database; deze proef bewijst dat elke nieuwe tabel van de indexer-engine, de definities, de
ontdekking, de Prowlarr-migratie, het onderhoud en de kosten rij voor rij terugkomt. Sleutels van indexers staan in
de kluis (``secrets``), niet in deze tabellen: de dump hier is zonder geheimen gemaakt.
"""

import json

from psycopg import sql

from mso import backups
from mso.db import jsonb, load_migrations

SHA = "ab" * 32
ROWS = {  # tabel -> één rij met ook de niet-standaardvelden
    "indexer_breakers": {"source_id": "direct:proef", "state": "open", "failures": 4, "opens": 2,
                         "open_until": "2031-01-02T03:04:05+00:00", "last_reason": "timeout"},
    "indexer_definitions": {"id": "proef-def", "version": 3, "sha256": SHA, "schema_version": 1, "register": "kanaal",
                            "trust": "kanaal", "state": "actief", "reason": "canary goed", "releasable": True,
                            "content": "id: proef-def\n", "provenance": jsonb({"licentie": "GPL-3.0-only"}),
                            "changes": jsonb(["zoekpad"]), "stats": jsonb({"ok": 9}), "baseline": jsonb({"ok": 8})},
    "definition_updates": {"register": "kanaal", "serial": 7, "manifest_sha": SHA, "definition": "proef-def",
                           "from_version": 2, "to_version": 3, "phase": "quarantaine", "outcome": "teruggevallen",
                           "reason": "meer fouten dan de vorige versie"},
    "indexer_catalog": {"id": "proef-cat", "catalog": "eigen", "trust": "beheerder", "catalog_version": "1",
                        "label": "Proef", "adapter": "newznab", "protocol": "usenet",
                        "url": "https://indexer.example", "languages": ["nl"], "categories": ["2000"],
                        "scopes": ["normal"], "access": jsonb({"model": "open"}),
                        "provenance": jsonb({"license": "GPL-3.0-only"}), "access_class": "K1",
                        "class_reason": "open"},
    "discovery_state": {"catalog_id": "proef-cat", "lifecycle": "proef", "reason": "proefperiode", "approved": True,
                        "owner_disabled": True, "direct_slug": "proef", "trial_until": "2031-01-02T03:04:05+00:00",
                        "ok_probes": 2, "consecutive_failures": 1, "last_error": "timeout"},
    "discovery_inbox": {"catalog_id": "proef-cat", "kind": "account_nodig", "title": "Account", "ask": "Maak aan",
                        "why": "Gratis account nodig", "yields": "Meer bronnen", "if_ignored": "Blijft uit",
                        "status": "afgehandeld", "decided_by": "beheerder"},
    "discovery_runs": {"trigger": "handmatig", "finished_at": "2031-01-02T03:04:05+00:00",
                       "steps": jsonb({"geladen": 1})},
    "prowlarr_migrations": {"status": "teruggedraaid", "step": 13, "base_url": "http://prowlarr.example",
                            "snapshot": jsonb({"native": False}), "inventory": jsonb({"indexers": 2}),
                            "plan": jsonb([{"slug": "proef"}]), "shadow": jsonb({"gelijk": 5}),
                            "approval": jsonb({"door": "beheerder"}), "effects": jsonb({"aangemaakt": ["proef"]}),
                            "log": jsonb([{"stap": 1}]), "created_by": "beheerder",
                            "finished_at": "2031-01-02T03:04:05+00:00"},
    "indexer_autopilot_state": {"slug": "proef", "manual_override": True, "override_reason": "eigen keuze",
                                "override_by": "beheerder", "status": "uit", "ok_retests": 1, "priority": 2,
                                "expected_enabled": False, "changes": jsonb([{"wat": "uit"}])},
    "indexer_autopilot_cycles": {"trigger": "rooster", "actor": "systeem", "mode": "advies",
                                 "summary": jsonb({"acties": 1})},
    "indexer_autopilot_actions": {"cycle_id": 1, "slug": "proef", "kind": "uitschakelen", "risk": "toestemming_nodig",
                                  "mode": "toestemming_nodig", "status": "teruggedraaid", "reason": "te veel fouten",
                                  "evidence": jsonb({"fouten": 9}), "change": jsonb({"enabled": False}),
                                  "snapshot": jsonb({"enabled": True}), "rollback_status": "teruggedraaid",
                                  "rolled_back_by": "beheerder", "outcome": "teruggedraaid", "actor": "systeem"},
    "indexer_autopilot_inbox": {"item_id": "a-1", "status": "gesluimerd",
                                "snooze_until": "2031-01-02T03:04:05+00:00", "decided_by": "beheerder"},
    "indexer_cost_subscriptions": {"source_id": "direct:proef", "amount_cents": 1250, "billing_period": "jaar",
                                   "period_start": "2030-12-01", "note": "proef", "updated_by": "beheerder"},
    "indexer_cost_simulations": {"source_id": "direct:proef", "status": "gestopt", "planned_days": 30,
                                 "started_by": "beheerder", "stopped_by": "beheerder",
                                 "result": jsonb({"gemist": 0})},
}
INDEXER = {"slug": "proef", "kind": "newznab", "label": "Proef", "url": "https://indexer.example",
           "adapter": "newznab", "definition_id": "proef-def", "access_class": "K2", "lifecycle": "proef",
           "auth_kind": "header", "origin": "ontdekking", "trial_until": "2031-01-02T03:04:05+00:00"}


def insert(db, table, row):
    db.execute(sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, row)),
        sql.SQL(",").join(sql.Placeholder() * len(row))), tuple(row.values()))


def snapshot(db):
    return {t: json.dumps([r["row"] for r in db.fetchall(
        sql.SQL("SELECT to_jsonb(t) AS row FROM {} AS t ORDER BY to_jsonb(t)::text").format(sql.Identifier(t)))],
        sort_keys=True) for t in (*ROWS, "direct_indexers")}


def test_nieuwe_tabellen_staan_in_de_migraties(db):
    """Bewaakt de lijst hierboven: elke tabel die 0700-0770 aanmaakt, hoort in deze proef."""
    made = {line.split()[2] for m in load_migrations() if 700 <= m.version <= 770
            for line in m.up.splitlines() if line.startswith("CREATE TABLE ")}
    assert made == set(ROWS)
    assert not set(ROWS) & set(backups.REFETCHABLE)  # geen van deze tabellen wordt zonder gegevens gedumpt
    for table in ROWS:
        assert db.scalar("SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",)), table


def test_backup_en_herstel_zet_alle_nieuwe_tabellen_exact_terug(admin, db):
    insert(db, "direct_indexers", INDEXER)
    for table, row in ROWS.items():
        insert(db, table, row)
    before = snapshot(db)
    assert all(json.loads(before[t]) for t in before)

    backup = backups.create_backup(actor="test")  # zonder geheimen (standaard)
    for table in ROWS:
        db.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))
    db.execute("UPDATE direct_indexers SET adapter=NULL, definition_id=NULL, access_class='K7', lifecycle='uit', "
               "auth_kind='api_key', origin='handmatig', trial_until=NULL WHERE slug='proef'")
    insert(db, "indexer_breakers", {"source_id": "direct:na-de-dump", "state": "open"})
    assert snapshot(db) != before

    backups.restore_backup(backup["id"], "test")
    assert snapshot(db) == before
