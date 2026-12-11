"""Indexer Definition Update Manager (architectuur §9, dreigingsmodel §4.10).

Een ronde verwerkt één overzicht (naam, versie en SHA-256 per definitie) uit een goedgekeurd register:

1. het overzicht zelf moet kloppen met een SHA-256 die via het vertrouwde kanaal kwam; elke afwijking, een
   teruggezette versie, een ontbrekende regel of een gewijzigd bestand weigert de **hele ronde** en verandert niets;
2. daarna wordt elke definitie los van de andere beoordeeld (herkomst, licentie, schema, compatibiliteit,
   gewijzigde velden): een defecte of verdachte definitie gaat in quarantaine en raakt geen andere indexer;
3. een goedgekeurde versie loopt ``staged → canary → actief``; zakt zij daarna door de ondergrens, dan wordt de
   vorige versie weer actief (``definition.rollback``).

Dit is eigen toestand van MSO: er wordt niets naar een extern systeem geschreven."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mso import state
from mso.audit import audit
from mso.db import get_db
from mso.features.discovery.classify import ALLOWED_LICENSES
from mso.features.indexer_definitions import interpreter, parser
from mso.features.indexer_definitions.parser import Definition, DefinitionRejected
from mso.features.indexer_engine import fetch as fetchlayer
from mso.features.indexer_engine.contract import SearchQuery
from mso.features.indexer_engine.errors import EngineError, classify

LOGGER = logging.getLogger(__name__)
STATES = ("staged", "canary", "actief", "vorige", "quarantaine", "ingetrokken")
CANARY_HOURS = 24
WATCH_HOURS = 72          # zo lang na activeren wordt de nieuwe versie met de vorige vergeleken
MIN_SAMPLES = 20          # minder metingen = geen oordeel
MARGIN = 0.10
MAX_PARSE_ERROR = 0.20
STALE_DAYS = 90
KEEP_PREVIOUS = 2         # vorige werkende versies die bewaard blijven
KEEP_REJECTED = 3
MAX_CHANGELOG = 50
MAX_MANIFEST = 1024 * 1024
MAX_ENTRIES = 1000
SUSPECT_FIELDS = ("links", "login", "protocol", "type")  # wijziging hierin = quarantaine tot een beheerder vrijgeeft
_ZERO = {"ok": 0, "failed": 0, "parse_errors": 0, "found": 0}
_SHA = r"^[0-9a-f]{64}$"


class RoundRejected(ValueError):
    """De hele ronde is geweigerd; er is niets gewijzigd."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class Provenance(BaseModel):
    """Herkomstregel per definitie (pariteit §5.3); de SHA-256 van het bestand staat in de regel van het overzicht."""

    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=80)
    retrieved: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    license: str = Field(min_length=1, max_length=60)
    modified: bool
    note: str = Field("", max_length=300)


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    version: int = Field(ge=1, le=10**9)
    sha256: str = Field(pattern=_SHA)
    path: str = Field("", pattern=r"^([A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*)?$", max_length=200)
    provenance: Provenance | None = None
    withdrawn: bool = False


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    register: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    serial: int = Field(ge=1, le=10**12)
    definitions: list[Entry] = Field(max_length=MAX_ENTRIES)


# ------------------------------------------------------------------ opslag
class MemoryStore:
    """Opslag in het geheugen (tests, en als vorm van de afspraak met ``StateStore``)."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.info: dict[str, Any] = {"registers": {}}

    def get(self, def_id: str) -> dict[str, Any] | None:
        return self.records.get(def_id)

    def put(self, record: dict[str, Any]) -> None:
        self.records[record["id"]] = record

    def all(self) -> list[dict[str, Any]]:
        return [self.records[k] for k in sorted(self.records)]

    def count(self) -> int:
        return len(self.records)

    def meta(self) -> dict[str, Any]:
        return self.info

    def set_meta(self, meta: dict[str, Any]) -> None:
        self.info = meta


class StateStore:
    """shortcut: één rij per definitie in ``system_state`` (bestaat al, gaat mee in de back-up). Lezen-wijzigen-
    schrijven is niet vergrendeld tussen API en worker; stap over op de tabellen uit
    ``migrations/0710_indexer_definitions.sql`` (actief sinds golf 2; de overstap zelf staat nog open)."""

    PREFIX = "indexer_definitions:"

    def get(self, def_id: str) -> dict[str, Any] | None:
        return state.get_state(f"{self.PREFIX}def:{def_id}")

    def put(self, record: dict[str, Any]) -> None:
        state.set_state(f"{self.PREFIX}def:{record['id']}", record)

    def all(self) -> list[dict[str, Any]]:
        return [r["value"] for r in get_db().fetchall(
            "SELECT value FROM system_state WHERE key LIKE %s ORDER BY key", (self.PREFIX + "def:%",))]

    def count(self) -> int:
        return int(get_db().scalar("SELECT count(*) FROM system_state WHERE key LIKE %s", (self.PREFIX + "def:%",)))

    def meta(self) -> dict[str, Any]:
        return state.get_state(self.PREFIX + "meta") or {"registers": {}}

    def set_meta(self, meta: dict[str, Any]) -> None:
        state.set_state(self.PREFIX + "meta", meta)


# ------------------------------------------------------------------ zuivere hulpfuncties
def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _flat(node: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(node, dict):
        return {k2: v for k, sub in node.items() for k2, v in _flat(sub, f"{prefix}{k}.").items()}
    if isinstance(node, list):
        return {k2: v for i, sub in enumerate(node) for k2, v in _flat(sub, f"{prefix}{i}.").items()}
    return {prefix.rstrip("."): node}


def changed_fields(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Paden (met punten) waarvan de waarde tussen twee versies verschilt, is toegevoegd of is verdwenen."""
    a, b = _flat(old), _flat(new)
    return sorted(k for k in a.keys() | b.keys() if a.get(k, ...) != b.get(k, ...))[:100]


def compat(defn: Definition, *, lan: bool = False) -> None:
    """Compatibiliteitsproef zonder netwerk: elke zoekvorm levert een verzoek binnen de eigen hosts en een leeg
    antwoord wordt binnen het budget gelezen. Een fout is een ``EngineError``."""
    for mode, _ in defn.modes:
        query = SearchQuery(kind=mode, q="proef", season=1, episode=1, imdb_id="tt0000001", tvdb_id=1,  # type: ignore[arg-type]
                            tmdb_id=1, categories=tuple(cat for _, cat in defn.categories))
        interpreter.build_request(defn, defn.links[0], query, {}, "K7" if lan else "K1")
    empty = {"html": b"<html><body></body></html>", "json": b"{}", "xml": b"<r/>"}[defn.response]
    interpreter.extract(defn, empty, budget=interpreter.Budget(seconds=1.0))


def _total(stats: dict[str, int]) -> int:
    return stats["ok"] + stats["failed"] + stats["parse_errors"]


def worse(new: dict[str, int], base: dict[str, int] | None) -> str | None:
    """Reden waarom ``new`` slechter is dan ``base``, of ``None``. Onder ``MIN_SAMPLES`` metingen geen oordeel.
    Vergeleken worden de gemeten aandelen met een vaste marge (geen betrouwbaarheidsinterval: bij weinig metingen
    zou een ondergrens een gezonde versie onterecht terugzetten)."""
    n = _total(new)
    if n < MIN_SAMPLES:
        return None
    if new["parse_errors"] / n > MAX_PARSE_ERROR:
        return f"onleesbare antwoorden boven de drempel ({new['parse_errors']} van {n})"
    if base is None or _total(base) < MIN_SAMPLES:
        return None
    if new["ok"] / n < base["ok"] / _total(base) - MARGIN:
        return "beschikbaarheid gezakt onder de waarde van de vorige versie"
    if new["found"] / max(new["ok"], 1) < base["found"] / max(base["ok"], 1) - MARGIN:
        return "vondstratio gezakt onder de waarde van de vorige versie"
    return None


def _download(url: str) -> bytes:
    host = (urlsplit(url).hostname or "").lower()
    result = fetchlayer.fetch(url, policy=fetchlayer.FetchPolicy(public_only=True, allowed_hosts=frozenset({host})))
    if result.status != 200:
        raise EngineError(classify(result).status if classify(result).status != "ok" else "error",
                          "Register gaf geen bestand")
    return result.body


def _default_audit(actor: str, action: str, summary: str, target: str, detail: dict[str, Any]) -> None:
    audit(actor, action, summary, target=target, detail=detail)


def _default_allowed() -> bool:
    return state.automation_allowed()


# ------------------------------------------------------------------ de manager
class UpdateManager:
    def __init__(self, store: Any = None, *, audit: Callable[..., None] = _default_audit,
                 allowed: Callable[[], bool] = _default_allowed,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.store = store or StateStore()
        self._audit, self._allowed, self._clock = audit, allowed, clock
        self._lock = threading.RLock()
        self._compiled: dict[tuple[str, str, bool], Definition] = {}

    # -------------------------------------------------------------- hulp
    def _now(self) -> str:
        return self._clock().isoformat()

    def _age_h(self, stamp: str) -> float:
        return (self._clock() - datetime.fromisoformat(stamp)).total_seconds() / 3600

    @staticmethod
    def _in(record: dict[str, Any], state: str) -> dict[str, Any] | None:
        hits = [v for v in record["versions"] if v["state"] == state]
        return max(hits, key=lambda v: v["version"]) if hits else None

    def _move(self, record: dict[str, Any], version: dict[str, Any], state: str, reason: str, actor: str,
              *, releasable: bool = False, action: str = "") -> None:
        """Eén overgang: toestand, wijzigingslog per definitie en een auditregel."""
        version.update(state=state, reason=reason, releasable=releasable, state_at=self._now())
        record["changelog"] = ([{"at": self._now(), "version": version["version"], "event": state, "detail": reason,
                                 "changes": version.get("changes", [])[:20]}] + record["changelog"])[:MAX_CHANGELOG]
        self._audit(actor, action or f"definition.{state}",
                    f"Definitie {record['id']} versie {version['version']}: {state}"
                    + (f" ({reason})" if reason else ""),
                    f"definition:{record['id']}", {"version": version["version"], "sha256": version["sha256"],
                                                   "state": state, "reason": reason})

    def _compile(self, version: dict[str, Any]) -> Definition | None:
        """De gekeurde definitie van een opgeslagen versie; eenmaal omgezet per SHA-256. Wat (na een strengere
        interpreter) niet meer door de keuring komt, levert ``None``."""
        key = (version["sha256"], str(version["version"]), bool(version.get("lan")))
        if key not in self._compiled:
            try:
                defn = parser.parse(version["content"], access_class="K7" if version.get("lan") else "K1")
            except DefinitionRejected:
                return None
            if len(self._compiled) > 2000:
                self._compiled.clear()
            self._compiled[key] = replace(defn, version=version["version"])
        return self._compiled[key]

    def _prune(self, record: dict[str, Any]) -> None:
        keep, previous, rejected = [], 0, 0
        for v in sorted(record["versions"], key=lambda v: v["version"], reverse=True):
            if v["state"] == "vorige":
                previous += 1
                if previous > KEEP_PREVIOUS:
                    continue
            elif v["state"] in ("quarantaine", "ingetrokken"):
                rejected += 1
                if rejected > KEEP_REJECTED:
                    continue
            keep.append(v)
        record["versions"] = keep

    # -------------------------------------------------------------- een ronde
    def run_round(self, register: str, manifest: bytes, expected_sha256: str, load: Callable[[Entry], bytes], *,
                  trust: str = "kanaal", lan: bool = False, actor: str = "systeem") -> dict[str, Any]:
        """Verwerk één overzicht. ``load`` haalt de inhoud van één regel op. ``RoundRejected`` = niets gewijzigd."""
        with self._lock:
            try:
                doc, digest, plan = self._plan(register, manifest, expected_sha256, load)
            except RoundRejected as exc:
                self._audit(actor, "definition.round_rejected", f"Definitieronde van {register} geweigerd: {exc}",
                            f"register:{register}", {"reason": exc.reason})
                raise
            report: dict[str, Any] = {"register": register, "serial": doc.serial, "staged": [], "quarantined": [],
                                      "unchanged": [], "withdrawn": [], "refused": []}
            for entry, content in plan:
                try:  # één defecte definitie mag de andere nooit raken
                    self._apply(register, trust, lan, entry, content, report, actor)
                except Exception as exc:
                    report["refused"].append({"id": entry.id, "reason": f"interne fout ({type(exc).__name__})"})
            meta = self.store.meta()
            meta["registers"][register] = {**meta["registers"].get(register, {}), "serial": doc.serial,
                                           "sha256": digest, "round_at": self._now()}
            self.store.set_meta(meta)
            self._audit(actor, "definition.round", f"Definitieronde {doc.serial} van {register} verwerkt",
                        f"register:{register}", {k: len(v) for k, v in report.items() if isinstance(v, list)})
            return report

    def _plan(self, register: str, manifest: bytes, expected: str,
              load: Callable[[Entry], bytes]) -> tuple[Manifest, str, list[tuple[Entry, bytes | None]]]:
        """Alle controles die de hele ronde kunnen weigeren; schrijft niets."""
        digest = _sha(manifest)
        if not hmac.compare_digest(digest, str(expected).strip().lower()):
            raise RoundRejected("overzicht", "De SHA-256 van het overzicht klopt niet met de vastgelegde waarde")
        if len(manifest) > MAX_MANIFEST:
            raise RoundRejected("overzicht", "Het overzicht is te groot")
        try:
            doc = Manifest.model_validate(fetchlayer.parse_json(manifest))
        except (EngineError, ValidationError):
            raise RoundRejected("overzicht", "Het overzicht is onleesbaar of heeft een onbekende vorm") from None
        if doc.register != register:
            raise RoundRejected("overzicht", "Het overzicht hoort bij een ander register")
        last = self.store.meta()["registers"].get(register, {})
        if doc.serial < last.get("serial", 0) or (doc.serial == last.get("serial") and digest != last.get("sha256")):
            raise RoundRejected("teruggezet", "Het overzicht is ouder dan de laatst verwerkte ronde")
        ids = [e.id for e in doc.definitions]
        if len(set(ids)) != len(ids):
            raise RoundRejected("overzicht", "Het overzicht noemt een definitie dubbel")
        owned = {r["id"] for r in self.store.all()
                 if r["register"] == register and any(v["state"] != "ingetrokken" for v in r["versions"])}
        missing = sorted(owned - set(ids))
        if missing:
            raise RoundRejected("ontbrekende_regel", f"Het overzicht mist een bekende definitie: {missing[0]}")
        plan: list[tuple[Entry, bytes | None]] = []
        for entry in doc.definitions:
            record = self.store.get(entry.id)
            if record is not None and record["register"] == register:
                known = {v["version"]: v["sha256"] for v in record["versions"]}
                if entry.version in known:
                    if known[entry.version] != entry.sha256:
                        raise RoundRejected("teruggezet", f"{entry.id}: zelfde versie met andere inhoud")
                    plan.append((entry, None))
                    continue
                if known and entry.version < max(known):
                    raise RoundRejected("teruggezet", f"{entry.id}: oudere versie dan de bekende")
            if entry.withdrawn or (record is not None and record["register"] != register):
                plan.append((entry, None))
                continue
            try:
                content = load(entry)
            except Exception:
                raise RoundRejected("bestand", f"{entry.id}: het bestand is niet op te halen") from None
            if not isinstance(content, bytes) or not hmac.compare_digest(_sha(content), entry.sha256):
                raise RoundRejected("bestand", f"{entry.id}: de SHA-256 van het bestand klopt niet")
            plan.append((entry, content))
        return doc, digest, plan

    def _apply(self, register: str, trust: str, lan: bool, entry: Entry, content: bytes | None,
               report: dict[str, Any], actor: str) -> None:
        record = self.store.get(entry.id)
        if record is not None and record["register"] != register:
            report["refused"].append({"id": entry.id, "reason": "naamkaping: dit id hoort bij een ander register"})
            self._audit(actor, "definition.refused", f"Definitie {entry.id} geweigerd: id hoort bij een ander register",
                        f"definition:{entry.id}", {"register": register})
            return
        if entry.withdrawn:
            if record is not None:
                for v in record["versions"]:
                    if v["state"] not in ("quarantaine", "ingetrokken"):
                        self._move(record, v, "ingetrokken", "ingetrokken door het register", actor)
                self.store.put(record)
                report["withdrawn"].append(entry.id)
            return
        if record is not None and content is None:
            record["confirmed_at"] = self._now()
            self.store.put(record)
            report["unchanged"].append(entry.id)
            return
        if content is None:
            return
        record = record or {"id": entry.id, "register": register, "trust": trust, "versions": [], "changelog": []}
        version: dict[str, Any] = {
            "version": entry.version, "sha256": entry.sha256, "schema_version": parser.SCHEMA_VERSION,
            "state": "staged", "reason": "", "releasable": False, "lan": lan,
            "content": content.decode("utf-8", "replace") if len(content) <= parser.MAX_BYTES else "",
            "provenance": {**entry.provenance.model_dump(), "sha256": entry.sha256} if entry.provenance else None,
            "added_at": self._now(), "state_at": self._now(), "changes": [], "stats": dict(_ZERO), "baseline": None,
            "watch_until": None}
        verdict = self._judge(entry, content, record, version, lan)
        for older in record["versions"]:  # een nog niet geactiveerde voorganger vervalt
            if older["state"] in ("staged", "canary"):
                self._move(record, older, "ingetrokken", f"vervangen door versie {entry.version}", actor)
        record["versions"].append(version)
        record["confirmed_at"] = self._now()
        if verdict is None:
            self._move(record, version, "staged", "gedownload en gevalideerd", actor)
            report["staged"].append(entry.id)
        else:
            self._move(record, version, "quarantaine", verdict[0], actor, releasable=verdict[1])
            report["quarantined"].append({"id": entry.id, "reason": verdict[0]})
        self._prune(record)
        self.store.put(record)

    def _judge(self, entry: Entry, content: bytes, record: dict[str, Any], version: dict[str, Any],
               lan: bool) -> tuple[str, bool] | None:
        """``(reden, vrij te geven door een beheerder)`` voor quarantaine, of ``None`` als de versie door mag."""
        if entry.provenance is None:
            return "herkomst: de herkomstregel ontbreekt (klasse K8)", False
        if entry.provenance.license not in ALLOWED_LICENSES:
            return "licentie: onbekend of niet te verenigen met GPL-3.0 (klasse K8)", False
        try:
            defn = parser.parse(content, access_class="K7" if lan else "K1")
        except DefinitionRejected as exc:
            return f"{exc.reason}: {exc}"[:300], False
        if defn.id != entry.id:
            return "naamkaping: het id in het bestand is niet het id uit het overzicht", False
        try:
            compat(defn, lan=lan)
        except EngineError as exc:
            return f"compatibiliteit: {exc.status}", False
        current = self._in(record, "actief") or self._in(record, "vorige")
        before = self._compile(current) if current else None
        if before is not None:
            version["changes"] = changed_fields(before.doc, defn.doc)
            suspect = sorted({c.split(".")[0] for c in version["changes"]} & set(SUSPECT_FIELDS))
            if suspect:
                return f"verdachte_wijziging: {', '.join(suspect)}", True
        return None

    # -------------------------------------------------------------- gefaseerde uitrol en terugval
    def advance(self, actor: str = "systeem") -> list[dict[str, Any]]:
        """Automatische stappen (volgen de automatiseringsmodus): hercontrole, terugval, kanarie-oordeel,
        ``staged → canary``. Geeft de overgangen terug."""
        events: list[dict[str, Any]] = []
        if not self._allowed():
            return events
        with self._lock:
            for record in self.store.all():
                before = [(v["version"], v["state"]) for v in record["versions"]]
                try:
                    self._advance_one(record, actor)
                except Exception:  # noqa: S112 - één defecte definitie mag de andere nooit raken
                    continue
                after = [(v["version"], v["state"]) for v in record["versions"]]
                if record.pop("_dirty", False) or before != after:
                    events += [{"id": record["id"], "version": v, "state": s} for v, s in after if (v, s) not in before]
                    self._prune(record)
                    self.store.put(record)
        return events

    def _advance_one(self, record: dict[str, Any], actor: str) -> None:
        for name in ("actief", "canary"):  # wat niet meer door de keuring komt, wordt niet meer gebruikt
            version = self._in(record, name)
            if version is not None and self._compile(version) is None:
                self._fall_back(record, version, "niet langer geldig onder het huidige schema", actor, False)
        active = self._in(record, "actief")
        if active is not None and active.get("watch_until"):
            why = worse(active["stats"], active["baseline"])
            if why:
                self._fall_back(record, active, why, actor, True)
            elif self._clock() >= datetime.fromisoformat(active["watch_until"]):
                active.update(baseline=None, watch_until=None)
                record["_dirty"] = True
        canary, active = self._in(record, "canary"), self._in(record, "actief")
        if canary is not None and self._age_h(canary["state_at"]) >= CANARY_HOURS:
            why = worse(canary["stats"], active["stats"] if active else None)
            if why:
                self._move(record, canary, "quarantaine", f"kanarie: {why}", actor, releasable=True)
            elif _total(canary["stats"]) >= MIN_SAMPLES:
                self._activate(record, canary, actor)
            # anders: te weinig metingen voor een oordeel. De kanarie blijft kanarie tot er genoeg metingen zijn of
            # een beheerder haar zelf promoveert (``promote``); nooit vanzelf actief op tijd alleen (audit N5, N3).
        staged = self._in(record, "staged")
        if staged is not None and self._in(record, "canary") is None:
            self._move(record, staged, "canary", "kanariefase gestart", actor)

    def _activate(self, record: dict[str, Any], version: dict[str, Any], actor: str) -> None:
        old = self._in(record, "actief")
        baseline = dict(old["stats"]) if old else dict(_ZERO)
        if old is not None:
            old.update(state="vorige", state_at=self._now(), baseline=None, watch_until=None)
        version.update(baseline=baseline, stats=dict(_ZERO),
                       watch_until=(self._clock() + timedelta(hours=WATCH_HOURS)).isoformat())
        self._move(record, version, "actief", f"na {_total(baseline)} metingen van de vorige versie", actor)

    def _fall_back(self, record: dict[str, Any], version: dict[str, Any], why: str, actor: str,
                   releasable: bool) -> None:
        """Zet ``version`` in quarantaine; was zij actief, dan wordt de jongste bruikbare vorige versie weer actief."""
        was_active = version["state"] == "actief"
        self._move(record, version, "quarantaine", f"terugval: {why}", actor, releasable=releasable)
        if not was_active:
            return
        for previous in sorted(record["versions"], key=lambda v: v["version"], reverse=True):
            if previous["state"] == "vorige" and self._compile(previous) is not None:
                previous.update(baseline=None, watch_until=None)
                self._move(record, previous, "actief", f"teruggezet na versie {version['version']}: {why}", actor,
                           action="definition.rollback")
                return

    # -------------------------------------------------------------- handelingen van een beheerder
    def _pick(self, def_id: str, number: int | None, state: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        record = self.store.get(def_id)
        hits = [v for v in (record or {"versions": []})["versions"]
                if (number is None or v["version"] == number) and (state is None or v["state"] == state)]
        if record is None or not hits:
            raise LookupError("Definitie of versie niet gevonden in deze toestand")
        return record, max(hits, key=lambda v: v["version"])

    def release(self, def_id: str, number: int, actor: str) -> dict[str, Any]:
        """Uit quarantaine vrijgeven kan alleen wat op inhoud door de keuring komt (nooit K8, script of challenge)."""
        with self._lock:
            record, version = self._pick(def_id, number, "quarantaine")
            if not version.get("releasable") or self._compile(version) is None:
                raise PermissionError(
                    "Deze versie is geweigerd op veiligheid, herkomst of schema en is niet vrij te geven")
            for other in record["versions"]:
                if other["state"] in ("staged", "canary"):
                    self._move(record, other, "ingetrokken", f"vervangen door versie {number}", actor)
            self._move(record, version, "staged", "vrijgegeven uit quarantaine door een beheerder", actor,
                       action="definition.released")
            self.store.put(record)
            return version

    def promote(self, def_id: str, number: int, actor: str) -> dict[str, Any]:
        """Eén stap verder door een beheerder (``staged → canary → actief``), ook als de automatisering uit staat."""
        with self._lock:
            record, version = self._pick(def_id, number)
            if version["state"] == "staged" and self._in(record, "canary") is None:
                self._move(record, version, "canary", "kanariefase gestart door een beheerder", actor)
            elif version["state"] == "canary" and self._compile(version) is not None:
                self._activate(record, version, actor)
            else:
                raise LookupError("Deze versie staat niet klaar voor een volgende stap")
            self._prune(record)
            self.store.put(record)
            return version

    def rollback(self, def_id: str, actor: str, reason: str) -> dict[str, Any]:
        with self._lock:
            record, version = self._pick(def_id, None, "actief")
            if self._in(record, "vorige") is None:
                raise LookupError("Er is geen vorige versie om naar terug te gaan")
            self._fall_back(record, version, reason[:200], actor, True)
            self.store.put(record)
            return record

    # -------------------------------------------------------------- metingen en lezen
    def observe(self, def_id: str, number: int, *, ok: int = 0, failed: int = 0, parse_errors: int = 0,
                found: int = 0) -> None:
        """Metingen van de engine per definitieversie: geslaagde en mislukte verzoeken, onleesbare antwoorden en
        verzoeken met minstens één resultaat."""
        with self._lock:
            try:
                record, version = self._pick(def_id, number)
            except LookupError:
                return
            for key, value in (("ok", ok), ("failed", failed), ("parse_errors", parse_errors), ("found", found)):
                version["stats"][key] += max(int(value), 0)
            self.store.put(record)

    def definition_for(self, def_id: str, *, canary: bool = False) -> Definition | None:
        """De actieve definitie; met ``canary`` (profiel Diagnose en het kanariedeel van het verkeer) de
        kanarieversie als die er is."""
        record = self.store.get(def_id) if def_id else None
        if record is None:
            return None
        version = (self._in(record, "canary") if canary else None) or self._in(record, "actief")
        return self._compile(version) if version else None

    def stale(self, record: dict[str, Any]) -> list[str]:
        """Redenen waarom de actieve versie als verouderde adapter telt (leeg = niet verouderd)."""
        active = self._in(record, "actief")
        if active is None:
            return []
        out = []
        if active.get("schema_version", 0) < parser.SCHEMA_VERSION:
            out.append("gekeurd onder een ouder schema")
        if record.get("confirmed_at") and self._age_h(record["confirmed_at"]) > STALE_DAYS * 24:
            out.append(f"al meer dan {STALE_DAYS} dagen niet bevestigd door het register")
        n = _total(active["stats"])
        if n >= MIN_SAMPLES and active["stats"]["parse_errors"] / n > MAX_PARSE_ERROR:
            out.append("veel onleesbare antwoorden: de bron is mogelijk gewijzigd")
        return out

    def view(self, record: dict[str, Any], *, content: bool = False) -> dict[str, Any]:
        versions = [{k: v for k, v in version.items() if content or k != "content"}
                    for version in sorted(record["versions"], key=lambda v: v["version"], reverse=True)]
        active = self._in(record, "actief")
        # metadata uit de actieve versie, anders de nieuwste die nog door de keuring komt (voor de keuzelijst)
        defn = next((d for d in (self._compile(v) for v in ([active] if active else []) + sorted(
            record["versions"], key=lambda v: v["version"], reverse=True)) if d is not None), None)
        return {"id": record["id"], "register": record["register"], "trust": record.get("trust", ""),
                "confirmed_at": record.get("confirmed_at"), "versions": versions, "stale": self.stale(record),
                "changelog": record["changelog"], "label": defn.name if defn else record["id"],
                "protocol": defn.protocol if defn else None, "links": list(defn.links) if defn else [],
                "active_version": active["version"] if active else None,
                "login_method": defn.login[0] if defn and defn.login else None}

    def overview(self) -> list[dict[str, Any]]:
        return [self.view(record) for record in self.store.all()]

    # -------------------------------------------------------------- één definitie of de meegeleverde set
    def _manifest(self, register: str, todo: dict[str, tuple[int, bytes, dict[str, Any]]]) -> bytes:
        """Een overzicht voor ``register`` met de nieuwe bestanden uit ``todo`` (id → versie, inhoud, herkomst) en
        elke andere bekende definitie van dat register ongewijzigd (een ontbrekende regel weigert de ronde)."""
        lines = {r["id"]: {"id": r["id"], "version": max(v["version"] for v in r["versions"]),
                           "sha256": max(r["versions"], key=lambda v: v["version"])["sha256"]}
                 for r in self.store.all() if r["register"] == register and r["versions"]}
        for def_id, (version, content, prov) in todo.items():
            lines[def_id] = {"id": def_id, "version": version, "sha256": _sha(content), "provenance": prov}
        serial = int(self.store.meta()["registers"].get(register, {}).get("serial", 0)) + 1
        return json.dumps({"register": register, "serial": serial, "definitions": list(lines.values())},
                          sort_keys=True).encode()

    def _to_active(self, def_id: str, number: int, actor: str) -> None:
        """``staged → canary → actief`` voor een versie die een beheerder (of de meegeleverde set) zelf inzet."""
        record, version = self._pick(def_id, number)
        if version["state"] == "staged":
            self.promote(def_id, number, actor)
            record, version = self._pick(def_id, number)
        if version["state"] == "canary":
            self.promote(def_id, number, actor)

    def install(self, content: bytes, *, register: str = "beheerder", activate: bool = True,
                actor: str = "systeem", provenance: dict[str, Any] | None = None) -> dict[str, Any]:
        """Eén definitie door de normale ronde: keuring (``parser.parse`` + ``compat``), SHA-256, een overzicht met
        het volgende volgnummer en de volgende versie voor dit id, quarantaine bij een verdachte wijziging en de
        auditregels van ``run_round``. ``DefinitionRejected``/``EngineError`` bij een weigering vooraf;
        ``RoundRejected`` als de ronde niet doorgaat; ``PermissionError`` bij een id van een ander register of bij
        het opnieuw activeren van exact een versie die op ``vorige`` of ``ingetrokken`` staat."""
        with self._lock:
            defn = parser.parse(content)
            compat(defn)
            record = self.store.get(defn.id)
            if record is not None and record["register"] != register:
                raise PermissionError(f"Definitie {defn.id} hoort bij register {record['register']}")
            same = next((v for v in (record or {"versions": []})["versions"] if v["sha256"] == defn.sha256), None)
            number = same["version"] if same else 1 + max((v["version"] for v in (record or {"versions": []})[
                "versions"]), default=0)
            if same is None:
                prov = provenance or {"source": f"ingevoerd door {actor}"[:200], "version": str(number),
                                      "retrieved": self._clock().date().isoformat(), "license": "GPL-3.0-only",
                                      "modified": False, "note": "door een beheerder aangeleverd via de API"}
                manifest = self._manifest(register, {defn.id: (number, content, prov)})
                self.run_round(register, manifest, _sha(manifest), lambda e: content, trust="beheerder",
                               actor=actor)
            if same is not None and activate and same["state"] in ("vorige", "ingetrokken"):
                # niet stil 200 zonder effect: terugzetten gaat via rollback, een ingetrokken versie niet opnieuw
                raise PermissionError(f"Deze versie bestaat al met status {same['state']} (versie "
                                      f"{same['version']}); er is niets gewijzigd")
            if activate:
                self._to_active(defn.id, number, actor)
            _, version = self._pick(defn.id, number)
            return {"id": defn.id, "version": number, "state": version["state"], "sha256": defn.sha256,
                    "protocol": defn.protocol, "label": defn.name, "links": list(defn.links)}

    def ensure_bundled(self, actor: str = "mso") -> list[str]:
        """Laad de meegeleverde definities die nog ontbreken (of een nieuwere meegeleverde versie) als ``actief``
        onder het register ``meegeleverd``. Idempotent. Een id van een ander register, een nieuwere bekende versie
        of een versie die een beheerder terugdraaide of in quarantaine zette wordt nooit overschreven."""
        from mso.features.indexer_definitions import bundled  # laat: alleen gegevens

        with self._lock:
            todo: dict[str, tuple[int, bytes, dict[str, Any]]] = {}
            for def_id, (version, text) in bundled.DEFINITIONS.items():
                record = self.store.get(def_id)
                if record is None or (record["register"] == bundled.REGISTER and version > max(
                        (v["version"] for v in record["versions"]), default=0)):
                    todo[def_id] = (version, text.encode(), bundled.provenance())
            if not todo:
                return []
            manifest = self._manifest(bundled.REGISTER, todo)
            report = self.run_round(bundled.REGISTER, manifest, _sha(manifest), lambda e: todo[e.id][1],
                                    trust=bundled.REGISTER, actor=actor)
            for def_id in report["staged"]:
                self._to_active(def_id, todo[def_id][0], actor)
            return list(report["staged"])

    # -------------------------------------------------------------- goedgekeurde registers
    def registers(self) -> dict[str, Any]:
        return self.store.meta()["registers"]

    def set_register(self, name: str, url: str, pin: str, actor: str) -> dict[str, Any]:
        """Keur een register goed (alleen een beheerder). ``pin`` is de SHA-256 van het overzicht dat verwerkt mag
        worden; die waarde komt via een kanaal dat de beheerder vertrouwt, niet van het register zelf."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
            raise ValueError("Ongeldige registernaam")
        if pin and not re.fullmatch(_SHA, pin):
            raise ValueError("De vastgelegde SHA-256 is ongeldig")
        try:
            parser.check_link(url.rsplit("/", 1)[0] + "/", lan=False)
        except DefinitionRejected as exc:
            raise ValueError(str(exc)) from None
        with self._lock:
            meta = self.store.meta()
            meta["registers"][name] = {**meta["registers"].get(name, {}), "url": url, "pin": pin}
            self.store.set_meta(meta)
        self._audit(actor, "definition.register", f"Register {name} goedgekeurd of bijgewerkt", f"register:{name}",
                    {"pin_set": bool(pin)})
        return meta["registers"][name]

    def check_registers(self, download: Callable[[str], bytes] = _download,
                        actor: str = "systeem") -> list[dict[str, Any]]:
        """Automatische controle op nieuwe definities. Een nieuw overzicht wordt alleen verwerkt als zijn SHA-256
        de vastgelegde waarde is; anders wacht het op vastlegging door een beheerder."""
        out = []
        for name, reg in sorted(self.registers().items()):
            if not reg.get("url"):
                continue
            status: dict[str, Any] = {"register": name}
            try:
                body = download(reg["url"])
                digest = _sha(body)
                if digest == reg.get("sha256"):
                    status["status"] = "ongewijzigd"
                elif not hmac.compare_digest(digest, str(reg.get("pin") or "")):
                    status.update(status="wacht_op_vastlegging", seen=digest)
                else:
                    status.update(status="verwerkt", report=self.run_round(
                        name, body, reg["pin"],
                        lambda entry, base=reg["url"]: download(urljoin(base, entry.path or f"{entry.id}.yml")),
                        actor=actor))
            except RoundRejected as exc:
                status.update(status="geweigerd", reason=exc.reason, message=str(exc))
            except EngineError as exc:
                status.update(status="fout", reason=exc.status)
            with self._lock:
                meta = self.store.meta()
                meta["registers"][name] = {**meta["registers"].get(name, {}), "checked_at": self._now(),
                                           "last_status": status["status"], "seen": status.get("seen", "")}
                self.store.set_meta(meta)
            out.append(status)
        return out


MANAGER = UpdateManager()


def ensure_bundled(manager: UpdateManager | None = None) -> list[str]:
    """De meegeleverde definities aanwezig en actief (zie ``UpdateManager.ensure_bundled``). Geeft de ids die nu
    zijn geladen; een fout laat het opstarten of de ontdekkingsronde nooit vallen."""
    try:
        return (manager or MANAGER).ensure_bundled()
    except Exception as exc:  # zonder meegeleverde definities werkt de rest gewoon door
        LOGGER.warning("meegeleverde definities niet geladen: %s", type(exc).__name__)
        return []
