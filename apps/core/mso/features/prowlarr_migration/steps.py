"""De dertien stappen van de overstap (architectuur §11.1). Elke stap is één aanroep, legt in ``prowlarr_migrations``
vast wat hij deed en hoe het terug moet, en is opnieuw uit te voeren: na een onderbreking wordt de laatste stap
nagelezen en herhaald zonder dubbel werk.

Grenzen: Prowlarr wordt alleen gelezen; MSO schrijft alleen in zijn eigen inrichting; vanaf stap 2 stopt de noodrem
of pauze elke stap, vanaf stap 5 is beheermodus nodig en vanaf stap 8 de uitdrukkelijke goedkeuring uit stap 7."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from psycopg.errors import UniqueViolation

from mso import backups, jobs, state
from mso import settings_registry as sr
from mso.audit import audit
from mso.connectors import base as cb
from mso.db import Database, get_db, jsonb, schema_version
from mso.features.indexers import prowlarr_sync, registry
from mso.features.newznab_server import keys
from mso.features.prowlarr_migration import inventory, plan, shadow
from mso.features.prowlarr_migration.inventory import ProwlarrUnavailable, Reader
from mso.security import UnsafeTarget, check_url, redact
from mso.vault import get_vault

PROWLARR_SOURCE = "search.prowlarr_enabled"
OBSERVE_DAYS = 14
JOB = "prowlarr_migration.observe"
NOT_NEEDED = ("Er is geen Prowlarr gekoppeld en er is geen adres opgegeven. Een installatie zonder Prowlarr heeft "
              "deze assistent niet nodig: MSO werkt er volledig zonder.")
JSON_COLS = ("snapshot", "inventory", "plan", "shadow", "approval", "effects")
STEP_INFO = [  # (titel, schrijft waar, omkeren)
    ("Voorcontrole", "nergens", "—"),
    ("Momentopname en inventaris", "MSO", "back-up terugzetten"),
    ("Koppelen en overdraagbaarheid", "MSO", "plan wissen"),
    ("Toegang en geheimen", "MSO", "sleutels wissen"),
    ("Native indexers aanmaken in proef", "MSO", "aangemaakte indexers verwijderen of uitzetten"),
    ("Testen en schaduwvergelijking", "MSO (metingen)", "—"),
    ("Poort en goedkeuring", "—", "—"),
    ("Native indexers activeren", "MSO", "terug naar proef"),
    ("Feeds klaarzetten", "MSO (consument); MediaGuard door de eigenaar", "consument intrekken"),
    ("Dubbel pad opheffen", "Prowlarr, door de eigenaar", "eigenaar zet de synchronisatie weer aan"),
    ("Prowlarr als zoekbron uitzetten", "MSO", "instelling weer aan"),
    ("Observatie en zelfstandigheidscontrole", "MSO", "—"),
    ("Afsluiten", "MSO", "koppeling weer inschakelen"),
]


@dataclass
class Hooks:
    """Aansluitpunten naar bestaande functies; tests vervangen ze zodat er niets het netwerk op gaat."""

    backup: Callable[[str], dict[str, Any]] = lambda actor: backups.create_backup(kind="manual", actor=actor)
    probe: Callable[[dict[str, Any]], dict[str, Any]] = registry.test
    native_search: Callable[[dict[str, Any], str, str], shadow.Found] = shadow.via_native


HOOKS = Hooks()


@dataclass
class Outcome:
    result: dict[str, Any]
    undo: str = "—"
    cols: dict[str, Any] = field(default_factory=dict)
    step: int | None = None  # afwijkende eindstand (niet doorgaan, of terugval naar stap 8)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ------------------------------------------------------------------ opslag
def get(run_id: int, db: Database | None = None) -> dict[str, Any]:
    run = (db or get_db()).fetchone("SELECT * FROM prowlarr_migrations WHERE id=%s", (run_id,))
    if run is None:
        raise HTTPException(404, detail="Onbekende migratie")
    return run


def active(db: Database | None = None) -> dict[str, Any] | None:
    return (db or get_db()).fetchone("SELECT * FROM prowlarr_migrations WHERE status='bezig'")


def persist(db: Database, run: dict[str, Any], actor: str, *, step: int, title: str, result: dict[str, Any],
            undo: str, action: str = "prowlarr_migration.step", **cols: Any) -> dict[str, Any]:
    """Leg de stap vast, samen met zijn auditregel. Optimistisch vergrendeld op stand en stap."""
    entry = {"step": step, "title": title, "at": _now(), "actor": actor, "result": result, "undo": undo}
    sets = ["step=%s", "log = log || %s", "updated_at=now()"]
    args: list[Any] = [cols.pop("new_step", run["step"]), jsonb([entry])]
    for name, value in cols.items():
        sets.append(f"{name}=%s")
        args.append(jsonb(value) if name in JSON_COLS else value)
    with db.tx() as conn:
        row = conn.execute(f"UPDATE prowlarr_migrations SET {', '.join(sets)} WHERE id=%s AND status=%s AND step=%s "
                           "RETURNING *", [*args, run["id"], run["status"], run["step"]]).fetchone()
        if row is None:
            raise HTTPException(409, detail="De migratie is intussen gewijzigd; laad de stand opnieuw")
        audit(actor, action, f"Prowlarr-overstap: {title}", target=str(run["id"]),
              detail={"stap": step, "resultaat": result}, conn=conn)
    return row


def start(url: str | None, api_key: str | None, actor: str, db: Database | None = None) -> dict[str, Any]:
    """Open de tijdelijke verbinding: de sleutel gaat alleen naar de kluis en wordt bij afsluiten of terugval gewist."""
    db = db or get_db()
    if active(db) is not None:
        raise HTTPException(409, detail="Er loopt al een migratie; rond die af of draai haar terug")
    if not url or not api_key:
        try:
            cfg = cb.load_config(prowlarr_sync.PROWLARR_ID, require_enabled=False)
        except cb.ConnectorNotConfigured:
            raise HTTPException(409, detail=NOT_NEEDED) from None
        url, api_key = url or cfg.url, api_key or cfg.secrets.get("api_key")
    if not api_key:
        raise HTTPException(409, detail="Er is geen API-sleutel van Prowlarr bekend; geef hem op bij de start")
    try:
        url = check_url(url, purpose="prowlarr")
    except UnsafeTarget as exc:
        raise HTTPException(422, detail=str(exc)) from None
    try:
        run = db.fetchone("INSERT INTO prowlarr_migrations(base_url, created_by) VALUES (%s,%s) RETURNING *",
                          (url, actor))
    except UniqueViolation:
        raise HTTPException(409, detail="Er loopt al een migratie; rond die af of draai haar terug") from None
    assert run is not None
    get_vault().set(inventory.vault_name(run["id"]), api_key)
    audit(actor, "prowlarr_migration.started", "Prowlarr-overstap gestart (tijdelijke, alleen-lezen verbinding)",
          target=str(run["id"]))
    return run


def reader(run: dict[str, Any]) -> Reader:
    key = get_vault().get(inventory.vault_name(run["id"]))
    if not key:
        raise ProwlarrUnavailable("de tijdelijke verbinding met Prowlarr is gesloten")
    return Reader(run["base_url"], key)


def _direct(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in run["plan"] if p["overdraagbaar"]]


def _probe(row: dict[str, Any]) -> dict[str, Any]:
    try:
        res = HOOKS.probe(row)
    except Exception as exc:  # een falende bron is een uitslag, geen afgebroken stap
        res = {"ok": False, "status": "error", "message": str(exc)}
    return {"ok": bool(res.get("ok")), "status": str(res.get("status") or "")[:40],
            "message": redact(str(res.get("message") or ""))[:300], "latency_ms": res.get("latency_ms")}


# ------------------------------------------------------------------ stappen 1–7: lezen, plannen, meten, goedkeuren
def step1(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    checks: list[dict[str, Any]] = []

    def add(naam: str, ok: bool, uitleg: str, blokkerend: bool = True) -> None:
        checks.append({"naam": naam, "ok": ok, "uitleg": uitleg, "blokkerend": blokkerend})

    try:
        status = reader(run).get("system/status")
        add("Prowlarr bereikbaar (alleen lezen)", True,
            f"versie {inventory._text(status.get('version'), 40) if isinstance(status, dict) else 'onbekend'}")
    except ProwlarrUnavailable as exc:
        add("Prowlarr bereikbaar (alleen lezen)", False, str(exc))
    add("Beheermodus", state.mode() in ("manage", "autopilot"), "Vanaf stap 5 wijzigt MSO zijn eigen inrichting")
    add("Geen noodrem of pauze", not state.hold() and not state.paused(), "Een noodrem of pauze stopt elke stap")
    space = backups.space_status(db)
    add("Vrije ruimte voor de back-up", bool(space["ok"]), "Stap 2 maakt een verse back-up van MSO")
    add("Schemaversie", True, str(schema_version(db)), False)
    failed = [c["naam"] for c in checks if c["blokkerend"] and not c["ok"]]
    if failed:
        raise HTTPException(409, detail="Voorcontrole niet gehaald: " + "; ".join(
            f"{c['naam']} ({c['uitleg']})" for c in checks if c["blokkerend"] and not c["ok"]))
    return Outcome({"controles": checks})


def step2(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    snapshot = run["snapshot"]
    if not snapshot:  # bij herhalen blijft de oorspronkelijke momentopname staan
        try:
            backup = HOOKS.backup(actor)
        except backups.BackupError as exc:
            raise HTTPException(409, detail=f"Zonder verse back-up gaat de migratie niet verder: {exc}") from None
        connector = db.fetchone("SELECT enabled FROM connectors WHERE id=%s", (prowlarr_sync.PROWLARR_ID,))
        snapshot = {"backup_id": backup.get("id"), "search_prowlarr_enabled": bool(sr.get(PROWLARR_SOURCE)),
                    "connector_enabled": bool(connector and connector["enabled"]),
                    "direct_indexers": {r["slug"]: r["enabled"] for r in registry.list_rows()}, "at": _now()}
    inv = inventory.collect(reader(run))
    return Outcome({"backup_id": snapshot["backup_id"], "indexers": len(inv["indexers"]),
                    "applications": len(inv["applications"]), "download_clients": len(inv["download_clients"]),
                    "proxies": len(inv["proxies"]), "tags": len(inv["tags"]),
                    "niet_gelezen": inv["niet_beschikbaar"]},
                   "back-up terugzetten als uiterste middel; de inventaris is alleen gelezen",
                   {"snapshot": snapshot, "inventory": inv})


def step3(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    items = plan.build(run["inventory"], db)
    return Outcome({"overdraagbaar": [p["name"] for p in items if p["overdraagbaar"]],
                    "niet_overdraagbaar": [{"name": p["name"], "mapping": p["mapping"], "reden": p["reden"]}
                                           for p in items if not p["overdraagbaar"]]},
                   "plan wissen (er is nog niets aangemaakt)", {"plan": items})


def step4(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    return Outcome({"klassen": {p["name"]: p["access_class"] for p in run["plan"] if p["access_class"]},
                    "overgenomen_geheimen": 0, "wacht_op_jou": plan.waiting(run["plan"])},
                   "ingevoerde sleutels wissen (gebeurt bij de terugval van de aangemaakte indexers)")


def step5(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    created: list[str] = []
    for p in _direct(run):
        if p["bestond_al"]:
            continue
        row = registry.get_row(p["slug"])
        if row is not None and row["url"] != p["url"]:
            raise HTTPException(409, detail=f"Er bestaat inmiddels een andere indexer met de naam '{p['slug']}'; "
                                            "draai de migratie terug en begin opnieuw")
        if row is None:
            # adapter, definitie en veldtoewijzing uit de catalogus (geen: de Newznab/Torznab-vorm van Prowlarr)
            setup = {"adapter": p.get("adapter"), "definition_id": p.get("definition_id"),
                     "mapping": p.get("veldtoewijzing")}
            registry.save({"kind": p["kind"], **{k: v for k, v in setup.items() if v},
                           "label": p["name"], "url": p["url"], "api_path": p["api_path"],
                           "enabled": False, "scopes": p["scopes"], "private": p["private"],
                           "daily_quota": p["daily_quota"],
                           "access_class": p["access_class"]}, slug=p["slug"])  # klasse uit de inventaris (B2)
        if p["slug"] not in created:
            created.append(p["slug"])
    return Outcome({"aangemaakt_in_proef": created,
                    "bestond_al": [p["slug"] for p in _direct(run) if p["bestond_al"]]},
                   "aangemaakte indexers verwijderen (of uitzetten); bestaande indexers blijven ongemoeid",
                   {"effects": {**run["effects"], "created": created}})


def differences(run: dict[str, Any], tests: dict[str, dict[str, Any]], report: dict[str, Any]) -> list[dict[str, str]]:
    """Alles wat na de overstap ontbreekt of anders werkt, in gewone taal."""
    out: list[dict[str, str]] = []
    for p in run["plan"]:
        if p["mapping"] == "eigen_registratie":
            continue
        if not p["overdraagbaar"]:
            out.append({"soort": p["mapping"], "indexer": p["name"], "uitleg": p["reden"]})
            continue
        test = tests.get(str(p["prowlarr_id"]), {})
        if not test.get("ok"):
            out.append({"soort": test.get("status") or "niet_getest", "indexer": p["name"],
                        "uitleg": test.get("message") or "De native indexer is niet getest."})
        out += [{"soort": "instelling", "indexer": p["name"], "uitleg": d} for d in p["afwijkend"]]
    for cat in report["gaten"]:
        s = report["per_categorie"][cat]
        out.append({"soort": "dekking", "indexer": "", "uitleg":
                    f"Categorie {cat}: native vond {s['gedeeld']} van de {s['prowlarr']} resultaten van Prowlarr."})
    inv = run["inventory"]
    for key in ("download_clients", "proxies", "applications"):
        if inv.get(key):
            out.append({"soort": "instelling", "indexer": "", "uitleg": plan.NOTES[key]})
    return out


def step6(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    vault = get_vault()
    tests: dict[str, dict[str, Any]] = {}
    for p in _direct(run):
        row = registry.get_row(p["slug"])
        if row is None:
            tests[str(p["prowlarr_id"])] = {"ok": False, "status": "ontbreekt", "message": "De indexer bestaat niet."}
        elif p["needs_key"] and not vault.has(registry.vault_name(p["slug"])):
            tests[str(p["prowlarr_id"])] = {"ok": False, "status": "wacht_op_sleutel",
                                            "message": "Voer eerst zelf de sleutel van deze indexer in."}
        else:
            tests[str(p["prowlarr_id"])] = _probe(row)
    ok = {int(pid) for pid, t in tests.items() if t["ok"]}
    report = shadow.compare(reader(run), run["plan"], ok, body.get("queries") or shadow.DEFAULT_QUERIES,
                            HOOKS.native_search)
    diffs = differences(run, tests, report)
    return Outcome({"getest": len(tests), "werkt": len(ok), "gaten": report["gaten"], "afwijkingen": len(diffs)},
                   cols={"shadow": {"tests": tests, "rapport": report, "afwijkingen": diffs, "at": _now()}})


def step7(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    sh = run["shadow"]
    if not any(t["ok"] for t in sh["tests"].values()):
        raise HTTPException(409, detail="Geen enkele native indexer werkt; de overstap kan niet doorgaan. Voer "
                                        "ontbrekende sleutels in en herhaal stap 6.")
    if not body.get("approve"):
        raise HTTPException(409, detail="Uitdrukkelijke goedkeuring nodig: bekijk de preview en de lijst met "
                                        "afwijkingen en bevestig daarna de overstap.")
    gaps = [d for d in sh["afwijkingen"] if d["soort"] != "instelling"]
    if gaps and not body.get("accept_gaps"):
        raise HTTPException(409, detail=f"Er zijn {len(gaps)} afwijkingen (ontbrekende indexers of dekking). Los ze "
                                        "op en herhaal stap 6, of accepteer ze uitdrukkelijk.")
    approval = {"by": actor, "at": _now(), "accepted_gaps": gaps}
    return Outcome({"goedgekeurd_door": actor, "geaccepteerde_afwijkingen": len(gaps)}, cols={"approval": approval})


# ------------------------------------------------------------------ stappen 8–13: overstappen
def step8(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    vault, activated, waiting, existing = get_vault(), [], [], []
    for p in _direct(run):
        ready = run["shadow"]["tests"].get(str(p["prowlarr_id"]), {}).get("ok") and (
            not p["needs_key"] or vault.has(registry.vault_name(p["slug"])))
        if p["bestond_al"] or p["slug"] in activated:
            existing += [p["slug"]] if p["bestond_al"] and ready else []  # telt mee, wordt nooit gewijzigd
            continue
        if ready and registry.get_row(p["slug"]) is not None:
            registry.save({"enabled": True}, slug=p["slug"])
            activated.append(p["slug"])
        else:
            waiting.append(p["slug"])
    return Outcome({"geactiveerd": activated, "blijft_in_proef": waiting, "prowlarr_blijft_bron": True},
                   "geactiveerde indexers terug naar proef (uit)",
                   {"effects": {**run["effects"], "activated": activated, "relies_on": [*activated, *existing]}})


def step9(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    effects = dict(run["effects"])
    row = db.fetchone("SELECT * FROM newznab_consumers WHERE id=%s", (effects.get("consumer_id"),))
    if row is None:
        row = keys.create_consumer("Sonarr/Radarr via MediaGuard (overstap)", "mediaguard-forks")
        effects["consumer_id"] = row["id"]
    base = keys.public_base_url() or "<adres van MSO>"
    return Outcome({
        "consumer_id": row["id"], "sleutel": f"…{row['key_hint']}",
        # De namen bevatten bewust geen woord uit MediaGuards anime-herkenning (ADR §10.3, besluit 4).
        "regels": [{"naam": "MSO Usenet", "soort": "Newznab", "adres": f"{base}/newznab", "pad": "/api",
                    "bereik": "beide"},
                   {"naam": "MSO Torrents", "soort": "Torznab", "adres": f"{base}/torznab", "pad": "/api",
                    "bereik": "beide"}],
        "handleiding": ["Zet MediaGuard in de stand 'direct' en voer deze twee regels daar zelf in.",
                        "Toon de sleutel van deze afnemer via het bestaande scherm met afnemers van de feeds.",
                        "MSO schrijft niets in MediaGuard, Sonarr of Radarr."]},
        "consument intrekken; de eigenaar zet MediaGuard zelf terug naar de vorige stand", {"effects": effects})


def step10(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    try:
        syncing = inventory.syncing_applications(reader(run))
    except ProwlarrUnavailable as exc:
        if not body.get("prowlarr_stopped"):
            raise HTTPException(502, detail=f"Prowlarr is niet te lezen ({exc}). Bevestig dat je Prowlarr zelf hebt "
                                            "gestopt, of herstel de verbinding en herhaal de stap.") from None
        return Outcome({"gecontroleerd": False, "bevestigd_door_eigenaar": True},
                       "de eigenaar zet de synchronisatie in Prowlarr zelf weer aan")
    if syncing:
        raise HTTPException(409, detail="Prowlarr synchroniseert nog naar: " + ", ".join(syncing) + ". "
                            + " ".join(plan.GUIDE_APPLICATIONS))
    return Outcome({"gecontroleerd": True, "synchroniserende_applicaties": []},
                   "de eigenaar zet de synchronisatie in Prowlarr zelf weer aan")


def step11(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    sr.put({PROWLARR_SOURCE: False}, actor, db)
    own: list[str] = []
    try:
        own = [inventory._text(i.get("name")) for i in inventory._rows(reader(run).get("indexer"))
               if prowlarr_sync.is_mso_indexer(i)]
    except ProwlarrUnavailable:
        pass
    effects = {**run["effects"], "prowlarr_source_off": True,
               "observe_until": run["effects"].get("observe_until")
               or (datetime.now(UTC) + timedelta(days=OBSERVE_DAYS)).isoformat()}
    return Outcome({"zoeken_via_prowlarr": False, "eigen_registratie_in_prowlarr": own,
                    "handeling": "Draai de eigen registratie van MSO in Prowlarr terug via de bestaande "
                                 "wijzigingsset onder Wijzigingen; deze assistent schrijft niets in Prowlarr."
                    if own else None, "observatie_tot": effects["observe_until"]},
                   "instelling 'Zoeken via Prowlarr' weer aan", {"effects": effects})


def independence(run: dict[str, Any]) -> dict[str, Any]:
    """Zelfstandigheidscontrole: werkt MSO zonder Prowlarr? Per geactiveerd protocol minstens één werkende bron."""
    by_slug = {p["slug"]: p for p in _direct(run)}
    results, working = [], set()
    relies_on = run["effects"].get("relies_on", [])
    for slug in relies_on:
        row = registry.get_row(slug)
        res = _probe(row) if row is not None and row["enabled"] else {"ok": False, "status": "uit", "message": ""}
        results.append({"slug": slug, **res})
        if res["ok"]:
            working.add(by_slug[slug]["protocol"])
    needed = {by_slug[s]["protocol"] for s in relies_on}
    source_off = not sr.get(PROWLARR_SOURCE)
    return {"zelfstandig": bool(source_off and needed and needed <= working), "zoeken_via_prowlarr": not source_off,
            "protocollen": sorted(needed), "werkend": sorted(working), "indexers": results}


def step12(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    check = independence(run)
    if not check["zelfstandig"]:
        # Automatische terugval: alleen MSO-intern, Prowlarr weer als bron (terug naar stap 8).
        sr.put({PROWLARR_SOURCE: True}, actor, db)
        return Outcome({**check, "teruggevallen": True, "uitleg": "Prowlarr is weer zoekbron; herhaal de stappen "
                        "vanaf 9 zodra de native indexers weer werken."},
                       cols={"effects": {**run["effects"], "prowlarr_source_off": False, "observe_until": None}},
                       step=8)
    until = run["effects"]["observe_until"]
    if datetime.now(UTC) < datetime.fromisoformat(until) and not body.get("finish_observation"):
        return Outcome({**check, "afgerond": False, "observatie_tot": until}, step=run["step"])
    return Outcome({**check, "afgerond": True, "observatie_tot": until})


def step13(run: dict[str, Any], body: dict[str, Any], actor: str, db: Database) -> Outcome:
    check = independence(run)
    if not check["zelfstandig"]:
        raise HTTPException(409, detail="MSO werkt nog niet zelfstandig; herhaal stap 12")
    was = db.fetchone("SELECT enabled FROM connectors WHERE id=%s", (prowlarr_sync.PROWLARR_ID,))
    db.execute("UPDATE connectors SET enabled=false, updated_at=now() WHERE id=%s", (prowlarr_sync.PROWLARR_ID,))
    get_vault().set(inventory.vault_name(run["id"]), None)  # de tijdelijke verbinding is hiermee gesloten
    return Outcome({"zelfstandig": True, "prowlarr_koppeling": "niet gebruikt", "advies":
                    "MSO gebruikt Prowlarr niet meer. Je kunt Prowlarr nu zelf stoppen; MSO verwijdert, stopt of "
                    "wijzigt Prowlarr nooit. Terugdraaien blijft mogelijk."},
                   "Prowlarr-koppeling weer inschakelen",
                   {"effects": {**run["effects"], "connector_was_enabled": bool(was and was["enabled"])},
                    "status": "afgerond", "finished_at": datetime.now(UTC)})


STEPS = [step1, step2, step3, step4, step5, step6, step7, step8, step9, step10, step11, step12, step13]


def run_step(run_id: int, n: int, body: dict[str, Any], actor: str, db: Database | None = None) -> dict[str, Any]:
    db = db or get_db()
    run = get(run_id, db)
    if run["status"] != "bezig":
        raise HTTPException(409, detail=f"Deze migratie is {run['status']}")
    if n not in (run["step"], run["step"] + 1) or not 1 <= n <= len(STEPS):
        raise HTTPException(409, detail=f"Stap {n} is nu niet aan de beurt; de volgende stap is {run['step'] + 1}")
    if n >= 2 and (state.hold() or state.paused()):
        raise HTTPException(409, detail="De noodrem of pauze staat aan; migratiestappen wachten")
    if n >= 5:
        state.require_manage_mode()
    if n >= 8 and not run["approval"]:
        raise HTTPException(409, detail="De overstap is nog niet goedgekeurd (stap 7)")
    try:
        out = STEPS[n - 1](run, body, actor, db)
    except ProwlarrUnavailable as exc:
        raise HTTPException(502, detail=f"Prowlarr is niet te lezen: {exc}") from None
    title = STEP_INFO[n - 1][0]
    row = persist(db, run, actor, step=n, title=title, result=out.result, undo=out.undo,
                  new_step=n if out.step is None else out.step, **out.cols)
    return {"step": n, "title": title, "result": out.result, "undo": out.undo, "run": view(row)}


# ------------------------------------------------------------------ weergave
def view(run: dict[str, Any]) -> dict[str, Any]:
    busy = run["status"] == "bezig"
    return {
        "id": run["id"], "status": run["status"], "step": run["step"],
        "volgende_stap": run["step"] + 1 if busy and run["step"] < len(STEPS) else None,
        "stappen": [{"n": i, "titel": t, "schrijft": w, "omkeren": u, "klaar": i <= run["step"]}
                    for i, (t, w, u) in enumerate(STEP_INFO, 1)],
        "verbinding": get_vault().status(inventory.vault_name(run["id"])),
        "inventory": run["inventory"],
        "preview": plan.preview(run["inventory"], run["plan"]) if run["plan"] else None,
        "shadow": run["shadow"], "approval": run["approval"], "effects": run["effects"], "log": run["log"],
        "created_by": run["created_by"], "created_at": run["created_at"], "updated_at": run["updated_at"],
        "finished_at": run["finished_at"],
    }


def set_secret(run_id: int, prowlarr_id: int, value: str, actor: str, db: Database | None = None) -> dict[str, Any]:
    """De eigenaar voert zelf de sleutel van één indexer in: alleen naar de kluis (``indexer.<slug>.api_key``)."""
    db = db or get_db()
    run = get(run_id, db)
    p = next((p for p in _direct(run) if p["prowlarr_id"] == prowlarr_id), None)
    if run["status"] != "bezig" or p is None:
        raise HTTPException(404, detail="Deze indexer hoort niet bij een lopende migratie")
    if p["bestond_al"]:
        raise HTTPException(409, detail="Deze indexer bestond al in MSO; de sleutel is niet gewijzigd")
    get_vault().set(registry.vault_name(p["slug"]), value)
    audit(actor, "prowlarr_migration.secret_set", f"Sleutel ingevoerd voor {p['name']}", target=str(run_id))
    return {"prowlarr_id": prowlarr_id, "slug": p["slug"], "sleutel": "ingesteld"}


# ------------------------------------------------------------------ observatie (stap 12) als periodieke taak
@jobs.handler(JOB)
def observe_job(ctx: jobs.JobContext) -> dict[str, Any]:
    run = active()
    if run is None or run["step"] != 11 or not state.automation_allowed():
        return {"skipped": True}
    return run_step(run["id"], 12, {}, "system")["result"]


def _observing() -> bool:
    try:
        run = active()
        return bool(run and run["step"] == 11)
    except Exception:
        return False


jobs.every(JOB, 3600, enabled=_observing)
