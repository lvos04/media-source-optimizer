"""SQL-injectie op de nieuwe API- en opslagpaden van de indexers (audit N5, N6).

Elke aanvalstekst gaat als gewone waarde door ``registry.save``, de indexer-API, de discovery-API en de
definitie-API. Het bewijs is drieledig: de tekst staat letterlijk in de kolom (dus als gebonden parameter
aangekomen), de getuige-rij en de tabellen bestaan daarna nog, en geen enkel pad antwoordt met een serverfout.
Draait tegen de PostgreSQL van de testopstelling; niets gaat het netwerk op."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import pytest

from mso import security
from mso.features.indexers import registry

AANVALLEN = (
    "x'; DROP TABLE direct_indexers; --",
    "x'); DELETE FROM direct_indexers; --",
    "' OR '1'='1",
    "x' UNION SELECT password_hash FROM users --",
    'x"; UPDATE direct_indexers SET access_class=\'K7\'; --',
    "%s; SELECT pg_sleep(5)",
    "x\\'; TRUNCATE indexer_catalog CASCADE; --",
    "K1' , access_class='K7",
)
TABELLEN = ("direct_indexers", "indexer_catalog", "sources", "users", "audit_log")
DIRECT = "/api/v1/indexers/direct"


@pytest.fixture()
def getuige(db: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Eén publieke bron (K1) die elke aanval moet overleven, met haar klasse onveranderd."""
    monkeypatch.setattr(registry, "validate_url", lambda url: security.check_url(url, purpose="indexer",
                                                                                 resolve=False))
    registry.save({"kind": "torznab", "label": "Getuige", "url": "https://getuige.example.org",
                   "access_class": "K1"}, slug="getuige")
    return db


def ongeschonden(db: Any, extra: int = 0) -> None:
    for tabel in TABELLEN:
        assert db.scalar("SELECT to_regclass(%s) IS NOT NULL", (f"public.{tabel}",)) is True, tabel
    assert db.scalar("SELECT count(*) FROM direct_indexers") == 1 + extra
    assert db.scalar("SELECT access_class FROM direct_indexers WHERE slug='getuige'") == "K1"


@pytest.mark.parametrize("aanval", AANVALLEN)
def test_registry_save_bindt_elke_waarde_als_parameter(getuige: Any, aanval: str) -> None:
    db = getuige
    registry.save({"kind": "torznab", "label": aanval, "url": "https://bron.example.org", "api_path": aanval,
                   "access_class": "K2"}, slug="bron")
    rij = db.fetchone("SELECT label, api_path, access_class FROM direct_indexers WHERE slug='bron'")
    assert (rij["label"], rij["api_path"], rij["access_class"]) == (aanval, aanval, "K2")  # letterlijk opgeslagen
    ongeschonden(db, extra=1)
    registry.save({"label": aanval + aanval}, slug="bron")                    # ook het wijzigpad
    assert db.scalar("SELECT label FROM direct_indexers WHERE slug='bron'") == aanval + aanval
    ongeschonden(db, extra=1)

    # klasse, adapter en definitie zijn keuzelijsten: de aanval wordt geweigerd vóór er iets geschreven is
    for veld in ("access_class", "adapter", "definition_id"):
        with pytest.raises(ValueError):
            registry.save({"kind": "torznab", "label": "x", "url": "https://x.example.org", veld: aanval},
                          slug="nieuw")
        with pytest.raises(ValueError):
            registry.save({veld: aanval}, slug="getuige")
    assert registry.get_row("nieuw") is None
    # de aanval als sleutel: zoeken en verwijderen raken alleen een rij die precies zo heet
    assert registry.get_row(aanval) is None and registry.delete(aanval) is False
    ongeschonden(db, extra=1)


@pytest.mark.parametrize("aanval", AANVALLEN)
def test_api_paden_bestand_tegen_sql_injectie(admin: Any, viewer: Any, getuige: Any, aanval: str) -> None:
    db = getuige
    basis = {"kind": "torznab", "url": "https://api.example.org"}
    gemaakt = admin.post(DIRECT, json={**basis, "label": aanval[:80], "access_class": "K3"})
    assert gemaakt.status_code == 200, gemaakt.text
    slug = gemaakt.json()["slug"]
    assert db.scalar("SELECT label FROM direct_indexers WHERE slug=%s", (slug,)) == aanval[:80]
    assert db.scalar("SELECT access_class FROM direct_indexers WHERE slug=%s", (slug,)) == "K3"

    # keuzevelden en het slugpatroon weigeren de tekst (422); een onbekende definitie ook
    for veld in ("access_class", "adapter", "slug", "kind"):
        assert admin.post(DIRECT, json={**basis, "label": "y", veld: aanval}).status_code == 422, veld
    assert admin.post(DIRECT, json={**basis, "label": "y", "adapter": "definition",
                                    "definition_id": aanval}).status_code == 422
    assert admin.patch(f"{DIRECT}/getuige", json={"access_class": aanval}).status_code == 422
    assert admin.patch(f"{DIRECT}/getuige", json={"adapter": "definition", "definition_id": aanval}
                       ).status_code == 422

    # de aanval als padsegment of filter: nooit een serverfout, nooit een treffer
    pad = quote(aanval, safe="")
    antwoorden = [
        admin.patch(f"{DIRECT}/{pad}", json={"label": "z"}),
        admin.delete(f"{DIRECT}/{pad}"),
        admin.post(f"/api/v1/discovery/entries/{pad}/choose"),
        admin.post(f"/api/v1/discovery/entries/{pad}/activate"),
        admin.post(f"/api/v1/discovery/entries/{pad}/disable", json={"reason": aanval}),
        admin.post(f"/api/v1/discovery/entries/{pad}/reactivate"),
        admin.post(f"/api/v1/discovery/entries/{pad}/secret", json={"value": aanval}),
        viewer.get("/api/v1/discovery/catalog", params={"access_class": aanval}),
        viewer.get("/api/v1/discovery/catalog", params={"lifecycle": aanval, "protocol": aanval}),
        viewer.get(f"/api/v1/definitions/{pad}"),
        admin.post(f"/api/v1/definitions/{pad}/rollback", json={"reason": aanval}),
    ]
    for antwoord in antwoorden:
        assert 400 <= antwoord.status_code < 500, (antwoord.request.url, antwoord.status_code, antwoord.text)
    assert viewer.get("/api/v1/discovery/status").status_code == 200
    assert viewer.get(DIRECT).status_code == 200
    assert db.scalar("SELECT count(*) FROM users") == 2          # beheerder en kijker bestaan nog
    ongeschonden(db, extra=1)
