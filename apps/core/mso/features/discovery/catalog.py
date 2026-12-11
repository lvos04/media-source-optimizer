"""Vertrouwde catalogi (architectuur §5.1): laden, integriteit, herkomst en classificatie (stappen 1–4).

Een catalogus is data: een JSON-document met regels plus herkomst. Er wordt niets van internet gehaald; een
beheerder levert de inhoud zelf aan (met SHA-256) en de meegeleverde catalogus zit in de code.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from mso.audit import audit
from mso.db import Database, get_db, jsonb
from mso.features.discovery import bundled
from mso.features.discovery.classify import classify

MAX_BYTES = 2_000_000
TRUST_ORDER = ("beheerder", "kanaal", "meegeleverd")  # oplopend vertrouwen

# Meegeleverde catalogus: eigen voorbeeldregels per protocolsoort en klasse (``bundled.py``). Een echte bron komt er
# pas in met een volledige herkomstregel en een nagelezen, verenigbare licentie (checklist L-1 en S3-4). Niets uit
# Jackett of Prowlarr is overgenomen.
BUNDLED: dict[str, Any] = bundled.CATALOG


class CatalogRejected(ValueError):
    """De catalogus is niet geladen (integriteit of schema); er is niets gewijzigd."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # onbekend veld = weigering


class Access(_Strict):
    kind: Literal["open", "free_account", "free_limited", "freemium", "paid", "invite", "private",
                  "self_hosted"] | None = None
    account: bool = False
    api_key: bool = False
    daily_quota: int = Field(0, ge=0, le=1_000_000)
    paid: bool = False
    invite_only: bool = False
    ratio_required: bool = False
    seed_obligation: bool = False
    challenge: bool = False
    automation_forbidden: bool = False
    terms_acceptance: bool = False
    terms_url: str = Field("", max_length=500)
    security_concern: str = Field("", max_length=300)
    example: bool = False  # voorbeeldregel op een gereserveerde naam: tonen, nooit beproeven of voorstellen


class Provenance(_Strict):
    """Herkomstregel (pariteit §5.3). Een ontbrekend veld weigert de catalogus niet maar geeft klasse K8."""

    source: str | None = Field(None, max_length=300)
    version: str | None = Field(None, max_length=100)
    retrieved: date | None = None
    license: str | None = Field(None, max_length=60)
    sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    modified: bool | None = None


class Entry(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    label: str = Field(min_length=1, max_length=120)
    adapter: Literal["newznab", "torznab", "spotweb", "rss", "http_json", "http_xml", "definition"]
    protocol: Literal["usenet", "torrent"]
    url: str = Field(min_length=1, max_length=500)
    api_path: str = Field("/api", max_length=200)
    languages: list[str] = Field(default_factory=list, max_length=20)
    categories: list[Literal["tv", "tv-anime", "movies", "movies-anime"]] = Field(default_factory=list)
    scopes: list[Literal["normal", "anime"]] = Field(default_factory=list)
    access: Access = Field(default_factory=Access)
    provenance: Provenance = Field(default_factory=Provenance)
    # adapter ``definition``: welke gekeurde definitie; http_json/http_xml/html: de veldtoewijzing. Beide worden bij
    # het aanmaken door ``registry.save`` opnieuw gekeurd.
    definition_id: str | None = Field(None, pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    mapping: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _fits_adapter(self) -> Entry:
        if (self.adapter == "definition") != bool(self.definition_id):
            raise ValueError("definition_id hoort bij (en alleen bij) de adapter definition")
        if self.mapping is not None and (self.adapter not in ("http_json", "http_xml")
                                         or len(json.dumps(self.mapping)) > 20_000):
            raise ValueError("mapping hoort alleen bij http_json of http_xml (hooguit 20 kB)")
        return self


def kind_for(e: dict[str, Any]) -> str:
    """De protocolfamilie in ``direct_indexers.kind`` (spotweb, torznab = torrent, newznab = usenet); welke adapter
    de bron bevraagt, staat apart in ``adapter``."""
    return "spotweb" if e["adapter"] == "spotweb" else "torznab" if e["protocol"] == "torrent" else "newznab"


def setup_of(e: dict[str, Any]) -> dict[str, Any]:
    """``definition_id`` en ``mapping`` van een opgeslagen catalogusregel (bewaard in ``access``: geen migratie)."""
    access = e.get("access") or {}
    return {k: access[k] for k in ("definition_id", "mapping") if access.get(k) is not None}


class CatalogFile(_Strict):
    catalog: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    version: str = Field(min_length=1, max_length=60)
    entries: list[Entry] = Field(max_length=2000)


def parse(content: str, *, sha256: str | None = None) -> CatalogFile:
    """Stap 2: integriteit (SHA-256 over de aangeleverde tekst) en schema."""
    raw = content.encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise CatalogRejected("Catalogus te groot")
    if sha256 is not None and hashlib.sha256(raw).hexdigest() != sha256.strip().lower():
        raise CatalogRejected("SHA-256 van de catalogus klopt niet")
    try:
        doc = CatalogFile.model_validate(json.loads(content))
    except (ValueError, ValidationError, RecursionError) as exc:
        detail = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else "geen geldige JSON"
        raise CatalogRejected(f"Catalogus voldoet niet aan het schema: {detail}") from exc
    ids = [e.id for e in doc.entries]
    if len(ids) != len(set(ids)):
        raise CatalogRejected("Catalogus bevat een id dubbel")
    return doc


def store(doc: CatalogFile, *, trust: str, actor: str, db: Database | None = None) -> dict[str, Any]:
    """Stappen 3–4: elke regel opnieuw classificeren en opslaan. Een minder vertrouwde catalogus overschrijft nooit
    een regel uit een meer vertrouwde. Regels die uit deze catalogus verdwenen zijn blijven staan als niet aanwezig."""
    db = db or get_db()
    classes: Counter[str] = Counter()
    skipped: list[str] = []
    with db.tx() as conn:
        for e in doc.entries:
            data = e.model_dump(mode="json")
            cls, reason = classify(data, trust=trust)
            owner = conn.execute("SELECT catalog, trust FROM indexer_catalog WHERE id=%s", (e.id,)).fetchone()
            if owner and owner["catalog"] != doc.catalog and (
                    TRUST_ORDER.index(owner["trust"]) >= TRUST_ORDER.index(trust)):
                skipped.append(e.id)
                continue
            conn.execute(
                "INSERT INTO indexer_catalog(id,catalog,trust,catalog_version,label,adapter,protocol,url,api_path,"
                "languages,categories,scopes,access,provenance,access_class,class_reason) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET "
                "catalog=EXCLUDED.catalog, trust=EXCLUDED.trust, catalog_version=EXCLUDED.catalog_version, "
                "label=EXCLUDED.label, adapter=EXCLUDED.adapter, protocol=EXCLUDED.protocol, url=EXCLUDED.url, "
                "api_path=EXCLUDED.api_path, languages=EXCLUDED.languages, categories=EXCLUDED.categories, "
                "scopes=EXCLUDED.scopes, access=EXCLUDED.access, provenance=EXCLUDED.provenance, "
                "access_class=EXCLUDED.access_class, class_reason=EXCLUDED.class_reason, present=true, "
                "updated_at=now()",
                (e.id, doc.catalog, trust, doc.version, e.label, e.adapter, e.protocol, e.url.strip().rstrip("/"),
                 e.api_path, e.languages, list(e.categories), list(e.scopes),
                 jsonb({**data["access"], **{k: data[k] for k in ("definition_id", "mapping") if data[k] is not None}}),
                 jsonb(data["provenance"]), cls, reason))
            conn.execute("INSERT INTO discovery_state(catalog_id) VALUES (%s) ON CONFLICT DO NOTHING", (e.id,))
            classes[cls] += 1
        conn.execute("UPDATE indexer_catalog SET present=false, updated_at=now() "
                     "WHERE catalog=%s AND present AND NOT (id = ANY(%s::text[]))",
                     (doc.catalog, [e.id for e in doc.entries]))
        result = {"catalog": doc.catalog, "version": doc.version, "trust": trust,
                  "loaded": sum(classes.values()), "classes": dict(sorted(classes.items())), "skipped": skipped}
        audit(actor, "discovery.catalog_load", f"Catalogus {doc.catalog} {doc.version} geladen",
              target=doc.catalog, detail=result, conn=conn)
    return result


def load_bundled(db: Database | None = None) -> dict[str, Any]:
    return store(CatalogFile.model_validate(BUNDLED), trust="meegeleverd", actor="mso", db=db)


def entries(db: Database | None = None, *, access_class: str | None = None, protocol: str | None = None,
            lifecycle: str | None = None, catalog_id: str | None = None) -> list[dict[str, Any]]:
    """Catalogusregels met hun levenscyclus (leesmodel voor de API en de workflow)."""
    return (db or get_db()).fetchall(
        "SELECT c.*, s.lifecycle, s.reason, s.approved, s.owner_disabled, s.duplicate_of, s.direct_slug, "
        "s.trial_until, s.ok_probes, s.consecutive_failures, s.last_probe_at, s.last_error, "
        "s.updated_at AS state_version "
        "FROM indexer_catalog c JOIN discovery_state s ON s.catalog_id = c.id "
        "WHERE (%(k)s::text IS NULL OR c.access_class = %(k)s) AND (%(p)s::text IS NULL OR c.protocol = %(p)s) "
        "AND (%(l)s::text IS NULL OR s.lifecycle = %(l)s) AND (%(i)s::text IS NULL OR c.id = %(i)s) "
        "ORDER BY c.access_class, c.label",
        {"k": access_class, "p": protocol, "l": lifecycle, "i": catalog_id})


def entry(catalog_id: str, db: Database | None = None) -> dict[str, Any] | None:
    return next(iter(entries(db, catalog_id=catalog_id)), None)
