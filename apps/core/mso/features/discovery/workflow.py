"""Workflow in 15 stappen en de levenscyclus (architectuur §5.3).

``ontdekt → wacht_op_jou → proef → actief → (quarantaine | uit)``. Elke overgang is een auditregel. Automatische
handelingen (aanmaken, activeren, uitzetten) gebeuren alleen als ``state.automation_allowed()`` waar is: beheermodus
of hoger, niet gepauzeerd, geen noodrem. Controles en voorstellen lopen altijd door. Er wordt nooit iets verwijderd.

Stappen 1–4 (laden, integriteit, herkomst, klasse) staan in ``catalog.py``. Wat andere sporen leveren (schaduwzoeken,
proefbeoordeling uit de scores, het gat voor betaaladvies) komt binnen via ``Hooks``.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException

from mso import settings_registry as sr
from mso import state
from mso.audit import audit
from mso.connectors import base as cb
from mso.db import Database, get_db, jsonb
from mso.features.discovery import catalog, inbox
from mso.features.discovery.settings import PREF_FREE_FIRST, PREF_MANUAL
from mso.features.indexers import registry
from mso.security import redact
from mso.vault import get_vault

LOGGER = logging.getLogger(__name__)
DECAY = "verval"  # reden van een actieve bron die tijdelijk terug is naar proef
DOWNLOADER = {"usenet": "sabnzbd", "torrent": "qbittorrent"}
SOURCE_KINDS = {"usenet": ["nzb_indexer", "spotweb"], "torrent": ["torrent_indexer"]}
EXAMPLE = "voorbeeldregel: laat zien hoe deze klasse werkt; het adres bestaat niet"
PROPOSAL_KINDS = ("account_nodig", "keuze_nodig", "voorwaarden", "betaling_overwegen")


class Stale(HTTPException):
    """De stand is intussen door iemand anders gewijzigd; er is niets overschreven."""

    def __init__(self) -> None:
        super().__init__(409, detail="De stand van deze bron is intussen gewijzigd; probeer het opnieuw")


def _probe(e: dict[str, Any]) -> dict[str, Any]:
    """Stap 10 (alleen lezen) via ``registry.test``: een catalogusbron (K1-K6) wordt via de engine beproefd, met
    het adresbeleid van haar klasse (audit N5, R2-1)."""
    row = registry.get_row(e["direct_slug"])
    if row is None or not _owns_row(e, row):
        return {"ok": False, "status": "missing", "message": "de indexer bestaat niet meer"}
    return registry.test(row)


def _assess(e: dict[str, Any]) -> str:
    """Stap 12 zonder scores: ``promote`` | ``extend`` | ``reject`` | ``wait``.

    shortcut: telt alleen goede en mislukte controles; de proefbeoordeling uit Scoring §6.4 komt hier via Hooks.
    """
    recovering = e["reason"].startswith(DECAY)
    if not recovering and e["trial_until"] and e["trial_until"] > datetime.now(UTC):
        return "wait"
    need = 1 if recovering else int(sr.get("discovery.trial_min_ok"))
    if e["ok_probes"] >= need and e["consecutive_failures"] == 0:
        return "promote"
    if not recovering and e["consecutive_failures"] >= int(sr.get("discovery.failures_before_disable")):
        return "reject"
    return "extend"


def _nothing(e: dict[str, Any]) -> None:
    return None


@dataclass
class Hooks:
    probe: Callable[[dict[str, Any]], dict[str, Any]] = _probe
    assess: Callable[[dict[str, Any]], str] = _assess
    # stap 11: begrensde schaduwmeting; zonder zoekorchestrator gebeurt er niets
    shadow: Callable[[dict[str, Any]], Any] = _nothing
    # onderbouwing van een aantoonbaar gat (§13) of None: geen meting → geen uitspraak
    gap: Callable[[dict[str, Any]], str | None] = _nothing


# ------------------------------------------------------------------ stand opslaan
def _save(db: Database, e: dict[str, Any], actor: str, *, lifecycle: str | None = None, reason: str | None = None,
          close: tuple[str, ...] | None = None, close_status: str = "vervallen", **cols: Any) -> None:
    """Schrijf de stand van één regel; bij een overgang hoort een auditregel. Optimistisch vergrendeld."""
    old = e["lifecycle"]
    new = {**e, **cols, "lifecycle": lifecycle or old, "reason": e["reason"] if reason is None else reason}
    with db.tx() as conn:
        row = conn.execute(
            "UPDATE discovery_state SET lifecycle=%(lifecycle)s, reason=%(reason)s, approved=%(approved)s, "
            "owner_disabled=%(owner_disabled)s, duplicate_of=%(duplicate_of)s, direct_slug=%(direct_slug)s, "
            "trial_until=%(trial_until)s, ok_probes=%(ok_probes)s, consecutive_failures=%(consecutive_failures)s, "
            "last_probe_at=%(last_probe_at)s, last_error=%(last_error)s, updated_at=clock_timestamp() "
            "WHERE catalog_id=%(id)s AND updated_at=%(state_version)s RETURNING updated_at", new).fetchone()
        if row is None:
            raise Stale()
        if close is not None:
            inbox.close_items(conn, e["id"], close or None, status=close_status, actor=actor)
        if new["lifecycle"] != old:
            audit(actor, "discovery.lifecycle", f"{e['label']}: {old} → {new['lifecycle']} ({new['reason']})",
                  target=e["id"], detail={"van": old, "naar": new["lifecycle"], "reden": new["reason"],
                                          "klasse": e["access_class"]}, conn=conn)
    e.update(new, state_version=row["updated_at"])


def _ask(db: Database, e: dict[str, Any], kind: str, why: str | None = None) -> bool:
    with db.tx() as conn:
        return inbox.open_item(conn, e["id"], kind, e["label"], why=why, **({"yields": why} if why else {}))


def _set_enabled(e: dict[str, Any], enabled: bool) -> None:
    row = registry.get_row(e["id"]) if e["direct_slug"] == e["id"] else None
    # uitzetten mag ook na een klassewijziging van de eigen rij (bijv. naar K8); aanzetten alleen bij volledig eigendom
    if row is not None and (_owns_row(e, row) if enabled else _host(row["url"]) == _host(e["url"])):
        registry.save({"enabled": enabled}, slug=e["id"])


def _owns_row(e: dict[str, Any], row: dict[str, Any]) -> bool:
    """Een rij in ``direct_indexers`` hoort alleen bij deze catalogusregel als de regel haar heeft aangemaakt en
    adres en klasse nog kloppen; anders is het een eigen indexer (van de beheerder) met dezelfde slug."""
    return (e.get("direct_slug") == e["id"] and _host(row["url"]) == _host(e["url"])
            and (row.get("access_class") or registry.DEFAULT_CLASS) == e["access_class"])


def _foreign(e: dict[str, Any]) -> bool:
    """Er bestaat een indexer met de slug van deze regel die niet van deze regel is: nooit aanraken."""
    return (row := registry.get_row(e["id"])) is not None and not _owns_row(e, row)


def _has_key(e: dict[str, Any]) -> bool:
    return get_vault().has(registry.vault_name(e["id"]))


def _trial_end() -> datetime:
    return datetime.now(UTC) + timedelta(days=int(sr.get("discovery.trial_days")))


# ------------------------------------------------------------------ stappen 5–7
def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return re.sub(r"^(www|api)\.", "", host)


def _norm(label: str) -> str:
    return re.sub(r"[^a-z0-9]", "", label.lower())


def _unsuitable(e: dict[str, Any]) -> str | None:
    """Stap 5: None als de regel bij deze installatie past, anders de reden."""
    if not cb.is_configured(DOWNLOADER[e["protocol"]]):
        return f"geen downloader voor {e['protocol']} gekoppeld"
    if not e["categories"]:
        return "geen categorie die bij de bibliotheek past"
    if not e["scopes"]:
        return "geen scope normal of anime"
    required = sr.get("search.required_languages") if "search.required_languages" in sr.REGISTRY else []
    if required and e["languages"] and not set(required) & set(e["languages"]):
        return "taal past niet bij de vereiste talen"
    return None


def _known(db: Database, rows: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Wat er al is (stap 6): hosts en namen van bestaande bronnen, en de eerste catalogusregel per host."""
    existing = registry.list_rows()
    by_slug = {r["slug"]: r for r in existing}
    own = {e["id"] for e in rows if e["id"] in by_slug and _owns_row(e, by_slug[e["id"]])}
    hosts: dict[str, str] = {}
    slugs: dict[str, str] = {}
    for r in existing:
        if r["slug"] not in own:
            hosts[_host(r["url"])] = slugs[r["slug"]] = f"direct:{r['slug']}"
    labels = {
        _norm(r["label"]): r["id"]
        for r in db.fetchall("SELECT id, label FROM sources WHERE origin IN ('prowlarr', 'direct') "
                             "AND NOT COALESCE((meta->>'removed')::boolean, false)")
        if r["id"].split(":", 1)[-1] not in own
    }
    first: dict[str, str] = {}
    for e in sorted(rows, key=lambda r: (-catalog.TRUST_ORDER.index(r["trust"]), r["id"])):
        if e["present"] and e["access_class"] != "K8":
            first.setdefault(_host(e["url"]), e["id"])
    return {"hosts": hosts, "slugs": slugs, "labels": labels, "first": first}


def _duplicate(e: dict[str, Any], known: dict[str, dict[str, str]]) -> str | None:
    host = _host(e["url"])
    other = known["first"].get(host)
    return (known["slugs"].get(e["id"]) or known["hosts"].get(host) or known["labels"].get(_norm(e["label"]))
            or (f"catalogus:{other}" if other and other != e["id"] else None))


def _requirements(db: Database, e: dict[str, Any], pref: str, hooks: Hooks) -> list[tuple[str, str | None]] | None:
    """Stap 7: de handelingen van de eigenaar die nog ontbreken (leeg = automatisch pad), of None als MSO voor deze
    klasse en voorkeur niets voorstelt."""
    cls, approved = e["access_class"], e["approved"]
    if db.scalar("SELECT count(*) FROM discovery_inbox WHERE catalog_id=%s AND kind='sleutel_verlopen' "
                 "AND status='open'", (e["id"],)):
        return [("sleutel_verlopen", None)]
    terms: list[tuple[str, str | None]] = []
    if e["access"].get("terms_acceptance") and not approved:
        terms.append(("voorwaarden", None))
    if cls == "K1":
        return [("keuze_nodig", None)] if pref == PREF_MANUAL and not approved else terms
    if cls in ("K2", "K3") or (cls in ("K4", "K6") and approved):
        return ([] if _has_key(e) else [("account_nodig", None)]) + terms
    if cls == "K4":
        gap = hooks.gap(e) if pref == PREF_FREE_FIRST else None
        return [("betaling_overwegen", gap)] if gap else None
    if cls == "K7":
        return [] if approved else [("keuze_nodig", None)]
    return None  # K5 en K6 zonder keuze: alleen tonen


def _may_promote(e: dict[str, Any], pref: str | None) -> bool:
    """Stap 13. ``pref`` None = een beheerder activeert zelf."""
    cls = e["access_class"]
    if e["owner_disabled"] and pref is not None:
        return False
    if e["access"].get("terms_acceptance") and not e["approved"]:
        return False
    if cls == "K1":
        return pref != PREF_MANUAL or e["approved"]
    if cls in ("K2", "K3"):
        return _has_key(e)
    if cls == "K4":
        return e["approved"] and _has_key(e)
    if cls == "K7":
        return e["approved"] and e["trust"] == "beheerder"
    return False  # K5: geen actie; K6: verplichtingen zijn nog geen vergrendelde grens; K8: nooit


def _create(e: dict[str, Any]) -> None:
    """Stap 9: de directe indexer aanmaken in de stand proef, uit voor productiezoekvragen. Adapter, definitie en
    veldtoewijzing gaan mee en worden door ``registry.save`` gekeurd (``ValueError`` bij een weigering). Een
    bestaande indexer met deze naam die niet door deze regel is aangemaakt (bijv. van de beheerder, met eigen
    sleutel) wordt nooit overschreven, ook niet als die na de laatste ronde is aangemaakt."""
    existing = registry.get_row(e["id"])
    if existing is not None and not _owns_row(e, existing):
        raise ValueError("Er bestaat al een eigen indexer met deze slug")
    registry.save({"kind": catalog.kind_for(e), "adapter": e["adapter"], **catalog.setup_of(e),
                   "label": e["label"], "url": e["url"], "api_path": e["api_path"], "enabled": False,
                   "scopes": list(e["scopes"]), "private": e["access_class"] in ("K5", "K6"),
                   "daily_quota": int(e["access"].get("daily_quota") or 0),
                   "access_class": e["access_class"]}, slug=e["id"],  # klasse uit de regel (B2)
                  create_only=existing is None)  # alleen de eigen rij van deze regel mag bijwerken


def _last_working(db: Database, e: dict[str, Any]) -> bool:
    own = registry.source_id({"kind": catalog.kind_for(e), "slug": e["direct_slug"]})
    return not db.scalar("SELECT count(*) FROM sources WHERE enabled AND kind = ANY(%s::text[]) AND id <> %s",
                         (SOURCE_KINDS[e["protocol"]], own))


# ------------------------------------------------------------------ één regel door de workflow
def _process(db: Database, e: dict[str, Any], pref: str, auto: bool, hooks: Hooks,
             known: dict[str, dict[str, str]], steps: Counter[str]) -> None:
    actor = "mso"
    if e["access_class"] == "K8":
        steps["4_geblokkeerd"] += 1
        with db.tx() as conn:  # een geblokkeerde bron wordt nooit voorgesteld
            inbox.close_items(conn, e["id"], PROPOSAL_KINDS)
        if e["lifecycle"] in ("wacht_op_jou", "proef", "actief"):
            _ask(db, e, "quarantaine_beoordelen", e["class_reason"])
            if auto:
                _set_enabled(e, False)
                _save(db, e, actor, lifecycle="quarantaine", reason="geblokkeerd: " + e["class_reason"],
                      close=PROPOSAL_KINDS)
        return
    if e["lifecycle"] in ("uit", "quarantaine"):
        return
    if _foreign(e):  # eigen indexer met dezelfde slug (ook bij een verouderde direct_slug): dubbel, nooit aanraken
        steps["6_dubbel"] += 1
        duplicate = f"direct:{e['id']}"
        if (e["lifecycle"], e["duplicate_of"], e["direct_slug"]) != ("ontdekt", duplicate, None):
            _save(db, e, actor, lifecycle="ontdekt", reason=f"al aanwezig als {duplicate}", duplicate_of=duplicate,
                  direct_slug=None, close=())
        return

    if e["lifecycle"] in ("ontdekt", "wacht_op_jou"):
        example = bool(e["access"].get("example"))  # meegeleverd voorbeeld: tonen, nooit beproeven of voorstellen
        parked = EXAMPLE if example else _unsuitable(e)
        if parked:
            steps["5_voorbeeld" if example else "5_ongeschikt"] += 1
        duplicate = None if parked else _duplicate(e, known)
        if duplicate:
            steps["6_dubbel"] += 1
            parked = f"al aanwezig als {duplicate}"
        needs = None if parked else _requirements(db, e, pref, hooks)
        if needs is None:
            parked = parked or "geen voorstel voor deze klasse of voorkeur"
            if (e["lifecycle"], e["reason"], e["duplicate_of"]) != ("ontdekt", parked, duplicate):
                _save(db, e, actor, lifecycle="ontdekt", reason=parked, duplicate_of=duplicate, close=())
            return
        if needs:
            steps["7_wacht_op_eigenaar"] += 1
            steps["8_inbox_nieuw"] += sum(_ask(db, e, kind, why) for kind, why in needs)
            waiting_for = "wacht op: " + ", ".join(kind for kind, _ in needs)
            if (e["lifecycle"], e["reason"]) != ("wacht_op_jou", waiting_for):
                _save(db, e, actor, lifecycle="wacht_op_jou", reason=waiting_for, duplicate_of=None)
            return
        blocked = None if auto else "wacht op beheermodus (of pauze of noodrem actief)"
        if blocked:
            if e["reason"] != blocked:
                _save(db, e, actor, reason=blocked, close=PROPOSAL_KINDS, close_status="afgehandeld")
            return
        try:  # stap 9
            _create(e)
        except ValueError as exc:  # bijv. een definitie die (nog) niet actief is: niets aangemaakt
            refused = f"niet aan te maken: {exc}"[:300]
            if e["reason"] != refused:
                _save(db, e, actor, reason=refused)
            return
        _save(db, e, actor, lifecycle="proef", reason="proefperiode gestart", direct_slug=e["id"],
              trial_until=_trial_end(), ok_probes=0, consecutive_failures=0, duplicate_of=None,
              close=PROPOSAL_KINDS, close_status="afgehandeld")
        steps["9_proef"] += 1

    if not e["direct_slug"]:
        return
    # stap 10: gezondheid en capabilities (alleen lezen, in elke modus)
    was_active = e["lifecycle"] == "actief"
    result = hooks.probe(e)
    steps["10_gecontroleerd"] += 1
    ok = bool(result.get("ok"))
    status = str(result.get("error_status") or result.get("status") or "")
    probe = {"last_probe_at": datetime.now(UTC), "ok_probes": e["ok_probes"] + 1 if ok else e["ok_probes"],
             "consecutive_failures": 0 if ok else e["consecutive_failures"] + 1,
             "last_error": None if ok else redact(str(result.get("message") or status))[:500]}
    if status == "challenge_required":  # MSO stopt en meldt het; er wordt niets opgelost of omzeild
        _ask(db, e, "challenge_gevraagd")
        if auto:
            _set_enabled(e, False)
        _save(db, e, actor, lifecycle="quarantaine" if auto else None,
              reason="challenge gevraagd" if auto else None, **probe)
        return
    if status in ("auth_error", "auth_failed"):
        _ask(db, e, "sleutel_verlopen")
        if auto:
            _set_enabled(e, False)
        _save(db, e, actor, lifecycle="wacht_op_jou" if auto else None,
              reason="wacht op: sleutel_verlopen" if auto else None, **probe)
        return
    _save(db, e, actor, **probe)
    if not auto:
        return

    if was_active:  # stap 14: bewaken; bij verval tijdelijk terug naar proef
        if e["consecutive_failures"] >= int(sr.get("discovery.failures_before_disable")):
            if _last_working(db, e):
                steps["14_laatste_bron_blijft_aan"] += 1
                return
            _set_enabled(e, False)
            _save(db, e, actor, lifecycle="proef", reason=f"{DECAY}: {e['last_error']}", ok_probes=0,
                  trial_until=datetime.now(UTC))
            steps["14_tijdelijk_uit"] += 1
        return

    steps["11_schaduw" if hooks.shadow(e) else "11_schaduw_overgeslagen"] += 1
    verdict = hooks.assess(e)  # stap 12
    if verdict == "promote":
        if not _may_promote(e, pref):
            if e["reason"] != "wacht op jouw keuze":
                _save(db, e, actor, reason="wacht op jouw keuze")
            return
        recovered = e["reason"].startswith(DECAY)
        _save(db, e, actor, lifecycle="actief", reason="hersteld" if recovered else "proef goed doorlopen")
        _set_enabled(e, True)
        steps["13_actief"] += 1
    elif verdict == "reject":  # stap 15: uitzetten met reden, nooit verwijderen
        _save(db, e, actor, lifecycle="uit", reason=f"proef afgewezen: {e['last_error']}", close=())
        steps["15_uit"] += 1
    elif verdict == "extend":
        _save(db, e, actor, trial_until=_trial_end())
        steps["12_verlengd"] += 1


def run(trigger: str = "handmatig", hooks: Hooks | None = None, db: Database | None = None) -> dict[str, Any]:
    """Eén ontdekkingsronde over alle catalogusregels. Eén kapotte regel houdt de ronde niet tegen."""
    db = db or get_db()
    hooks = hooks or Hooks()
    run_id = db.scalar("INSERT INTO discovery_runs(trigger) VALUES (%s) RETURNING id", (trigger,))
    steps: Counter[str] = Counter()
    from mso.features.indexer_definitions import updater  # laat: de definities kennen de ontdekking niet

    updater.ensure_bundled()  # de definities achter de meegeleverde regels eerst (idempotent)
    if catalog.BUNDLED["entries"]:
        steps["1_geladen"] = catalog.load_bundled(db)["loaded"]
    pref = str(sr.get("indexers.onboarding_preference"))
    auto = state.automation_allowed()
    rows = catalog.entries(db)
    known = _known(db, rows)
    for e in rows:
        if not e["present"]:
            continue
        try:
            _process(db, e, pref, auto, hooks, known, steps)
        except Stale:
            steps["overgeslagen_gewijzigd"] += 1
        except Exception as exc:
            LOGGER.warning("ontdekking: regel %s overgeslagen (%s)", e["id"], type(exc).__name__)
            steps["fouten"] += 1
    result = {"run_id": run_id, "trigger": trigger, "preference": pref, "automation": auto,
              "entries": len(rows), "steps": dict(sorted(steps.items()))}
    db.execute("UPDATE discovery_runs SET finished_at=now(), steps=%s WHERE id=%s",
               (jsonb({k: result[k] for k in ("preference", "automation", "entries", "steps")}), run_id))
    return result


# ------------------------------------------------------------------ handelingen van een beheerder
def _get(db: Database, catalog_id: str) -> dict[str, Any]:
    e = catalog.entry(catalog_id, db)
    if e is None:
        raise HTTPException(404, detail="Onbekende catalogusregel")
    return e


def _refuse(e: dict[str, Any], *classes: str) -> None:
    if e["access_class"] == "K8":
        raise HTTPException(409, detail="Deze bron is geblokkeerd (K8) en is niet te activeren: " + e["class_reason"])
    if e["access_class"] in classes:
        raise HTTPException(409, detail=f"Voor klasse {e['access_class']} onderneemt MSO deze handeling niet")


def _require_writable() -> None:
    """Een handeling die een indexer aan of uit zet: alleen in beheermodus en niet tijdens de noodrem."""
    state.require_manage_mode()
    if state.hold():
        raise HTTPException(409, detail="De noodrem is actief; hef die eerst op voordat je een bron wijzigt")


def choose(catalog_id: str, actor: str, db: Database | None = None) -> dict[str, Any]:
    """De eigenaar kiest voor deze bron (en aanvaardt daarmee zelf de voorwaarden of verplichtingen)."""
    db = db or get_db()
    e = _get(db, catalog_id)
    _refuse(e, "K5")
    creatable = state.automation_allowed() and _creatable(db, e)  # 409 vóór er iets wijzigt
    _save(db, e, actor, approved=True, close=("keuze_nodig", "voorwaarden", "betaling_overwegen"),
          close_status="afgehandeld")
    audit(actor, "discovery.choice", f"Gekozen voor {e['label']} ({e['access_class']})", target=e["id"])
    if creatable:  # anders maakt de volgende ronde haar aan
        _start_trial(db, e, actor, "proefperiode gestart na keuze van een beheerder")
    return e


def _creatable(db: Database, e: dict[str, Any]) -> bool:
    """Een beheerder kan deze regel nu zelf als indexer laten aanmaken (geen voorbeeld, nog geen indexer, en
    niets meer nodig van de eigenaar). ``duplicate_of`` komt uit de laatste ronde en kan verouderd zijn: stap 6
    wordt hier vers tegen de database herhaald, en een bestaande indexer geeft 409 (niets gewijzigd)."""
    if not (not e["access"].get("example") and not e["direct_slug"] and not e["duplicate_of"] and e["present"]
            and e["lifecycle"] in ("ontdekt", "wacht_op_jou") and _may_promote({**e, "approved": True}, None)
            and _unsuitable(e) is None):  # stap 5 geldt ook voor een keuze: zonder downloader geen indexer
        return False
    duplicate = (f"direct:{e['id']}" if registry.get_row(e["id"]) is not None
                 else _duplicate(e, _known(db, catalog.entries(db))))
    if duplicate:
        raise HTTPException(409, detail=f"Deze bron is al aanwezig als {duplicate}; er is niets aangemaakt of "
                                        "overschreven")
    return True


def _start_trial(db: Database, e: dict[str, Any], actor: str, reason: str) -> None:
    try:
        _create(e)
    except ValueError as exc:
        raise HTTPException(409, detail=f"Deze bron is niet aan te maken: {exc}") from None
    _save(db, e, actor, lifecycle="proef", reason=reason, direct_slug=e["id"], trial_until=_trial_end(),
          ok_probes=0, consecutive_failures=0, duplicate_of=None, close=PROPOSAL_KINDS, close_status="afgehandeld")


def set_secret(catalog_id: str, value: str, actor: str, db: Database | None = None) -> dict[str, Any]:
    """Sleutel of cookie van de eigenaar naar de kluis (``indexer.<slug>.api_key``); nooit in een tabel of log."""
    db = db or get_db()
    e = _get(db, catalog_id)
    _refuse(e, "K5")
    if _foreign(e):
        raise HTTPException(409, detail="Er bestaat al een eigen indexer met deze slug; diens sleutel wordt niet "
                                        "overschreven")
    get_vault().set(registry.vault_name(e["id"]), value)
    with db.tx() as conn:
        inbox.close_items(conn, e["id"], ("account_nodig", "sleutel_verlopen"), status="afgehandeld", actor=actor)
        audit(actor, "discovery.secret_set", f"Sleutel ingevoerd voor {e['label']}", target=e["id"], conn=conn)
    return e


def activate(catalog_id: str, actor: str, db: Database | None = None) -> dict[str, Any]:
    db = db or get_db()
    e = _get(db, catalog_id)
    _refuse(e, "K5", "K6")
    state.require_manage_mode()
    if e["access"].get("example"):
        raise HTTPException(409, detail="Een voorbeeldregel heeft geen bestaand adres en is niet te activeren")
    if _foreign(e):  # ook bij een verouderde direct_slug: de eigen indexer niet aanzetten of als actief tonen
        raise HTTPException(409, detail=f"Deze bron is al aanwezig als direct:{e['id']}; er is niets aangemaakt of "
                                        "overschreven")
    e["approved"] = True  # deze handeling ís de keuze
    if _creatable(db, e):  # nog geen indexer: nu aanmaken (met adapter en definitie) en direct activeren
        _start_trial(db, e, actor, "aangemaakt door een beheerder")
    if e["lifecycle"] != "proef" or not e["direct_slug"]:
        why = None if e["direct_slug"] else _unsuitable(e)
        raise HTTPException(409, detail=f"Deze bron is nu niet aan te maken: {why}" if why
                            else "Alleen een bron in de stand proef kan worden geactiveerd")
    if not _may_promote(e, None):
        raise HTTPException(409, detail="Voer eerst de sleutel in; zonder sleutel kan deze bron niet aan")
    _save(db, e, actor, lifecycle="actief", reason="geactiveerd door een beheerder", owner_disabled=False,
          close=PROPOSAL_KINDS, close_status="afgehandeld")
    _set_enabled(e, True)
    return e


def disable(catalog_id: str, actor: str, reason: str, db: Database | None = None) -> dict[str, Any]:
    """Uitzetten met reden (nooit verwijderen). Een door de eigenaar uitgezette bron gaat nooit vanzelf weer aan."""
    db = db or get_db()
    e = _get(db, catalog_id)
    _require_writable()
    _set_enabled(e, False)
    _save(db, e, actor, lifecycle="uit", reason=f"uitgezet door een beheerder: {reason}", owner_disabled=True,
          close=())
    return e


def reactivate(catalog_id: str, actor: str, db: Database | None = None) -> dict[str, Any]:
    """Terug uit ``uit`` of ``quarantaine`` naar proef (of ontdekt als er nog geen indexer is)."""
    db = db or get_db()
    e = _get(db, catalog_id)
    _refuse(e)
    _require_writable()
    if e["lifecycle"] not in ("uit", "quarantaine"):
        raise HTTPException(409, detail="Alleen een bron die uit staat of in quarantaine is kan terug")
    has_row = (row := registry.get_row(e["id"])) is not None and _owns_row(e, row)
    _save(db, e, actor, lifecycle="proef" if has_row else "ontdekt", reason="teruggezet door een beheerder",
          owner_disabled=False, ok_probes=0, consecutive_failures=0, trial_until=_trial_end(),
          direct_slug=e["direct_slug"] if has_row else None,
          close=("quarantaine_beoordelen", "challenge_gevraagd"), close_status="afgehandeld")
    return e
