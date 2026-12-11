"""Vertrouwde catalogi (architectuur §5.1): integriteit, schema, herkomst en vertrouwensvolgorde."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from mso.features.discovery import bundled, catalog
from mso.features.discovery.classify import ALLOWED_LICENSES, PROVENANCE_FIELDS

PROV = {"source": "eigen/voorbeeld", "version": "1", "retrieved": "2026-12-01", "license": "MIT",
        "sha256": "a" * 64, "modified": False}


def regel(cid: str = "open-nzb", **kw: Any) -> dict[str, Any]:
    return {"id": cid, "label": cid, "adapter": "newznab", "protocol": "usenet", "url": f"https://{cid}.example.org",
            "categories": ["tv"], "scopes": ["normal"], "access": {"kind": "open"}, "provenance": PROV, **kw}


def tekst(*regels: dict[str, Any], naam: str = "proef") -> str:
    return json.dumps({"catalog": naam, "version": "1", "entries": list(regels)})


def test_parse_controleert_sha256_en_schema() -> None:
    goed = tekst(regel())
    som = hashlib.sha256(goed.encode()).hexdigest()
    assert catalog.parse(goed, sha256=som).entries[0].id == "open-nzb"
    with pytest.raises(catalog.CatalogRejected, match="SHA-256"):
        catalog.parse(goed, sha256="0" * 64)
    with pytest.raises(catalog.CatalogRejected, match="schema"):
        catalog.parse("{geen json")
    with pytest.raises(catalog.CatalogRejected, match="schema"):  # onbekend veld = weigering
        catalog.parse(tekst(regel(script="alert(1)")))
    with pytest.raises(catalog.CatalogRejected, match="schema"):
        catalog.parse(tekst(regel(access={"kind": "open", "captcha_solver": "x"})))
    with pytest.raises(catalog.CatalogRejected, match="schema"):
        catalog.parse(tekst(regel(cid="Niet Geldig")))
    with pytest.raises(catalog.CatalogRejected, match="dubbel"):
        catalog.parse(tekst(regel(), regel()))
    with pytest.raises(catalog.CatalogRejected, match="groot"):
        catalog.parse(" " * (catalog.MAX_BYTES + 1))


def test_meegeleverde_catalogus_heeft_alleen_volledige_herkomst() -> None:
    doc = catalog.CatalogFile.model_validate(catalog.BUNDLED)
    assert doc.entries
    for e in doc.entries:
        prov = e.provenance.model_dump()
        assert all(prov[f] not in (None, "") for f in PROVENANCE_FIELDS), e.id
        assert prov["license"] in ALLOWED_LICENSES, e.id
        assert not any(p in prov["source"].lower() for p in ("jackett", "prowlarr", "cardigann")), e.id


def test_meegeleverde_catalogus_is_eigen_voorbeeldwerk_zonder_k8(db: Any) -> None:
    """Clean-room: elke voorbeeldregel staat op een gereserveerde naam; de echte regels zijn open torrentbronnen
    (K1) zonder voorbeeldvlag. Elke regel heeft een kloppende SHA-256 en geen K8."""
    for raw in bundled.ENTRIES:
        assert raw["provenance"]["sha256"] == bundled.digest(raw), raw["id"]  # een gewijzigde regel valt op
        assert not raw["access"].get("challenge"), raw["id"]
    for raw in bundled.EXAMPLES:
        assert raw["url"].endswith(".example") and raw["access"]["example"] is True, raw["id"]
    for raw in bundled.OPEN_TORRENTS:
        assert raw["access"] == {"kind": "open"} and raw["protocol"] == "torrent", raw["id"]
        assert raw["url"].startswith("https://") and not raw["url"].endswith(".example"), raw["id"]
    assert bundled.ENTRIES == bundled.EXAMPLES + bundled.OPEN_TORRENTS
    uit = catalog.load_bundled()
    assert uit["loaded"] == len(bundled.ENTRIES) and "K8" not in uit["classes"]
    assert set(uit["classes"]) == {"K1", "K2", "K3", "K4", "K5", "K6"}
    assert uit["classes"]["K1"] == 4 + len(bundled.OPEN_TORRENTS)
    assert {e["adapter"] for e in catalog.entries(access_class="K1")} == {"newznab", "torznab", "spotweb", "rss",
                                                                          "definition"}
    text = " ".join(json.dumps(e) for e in bundled.ENTRIES).lower()
    assert not any(p in text for p in ("jackett", "prowlarr", "cardigann", "captcha"))


def test_opslaan_classificeert_en_bewaart_herkomst(db: Any) -> None:
    doc = catalog.parse(tekst(regel(), regel("gesloten", access={"kind": "open", "challenge": True}),
                              regel("zonder-licentie", provenance={**PROV, "license": None})))
    uit = catalog.store(doc, trust="kanaal", actor="test")
    assert uit["loaded"] == 3 and uit["classes"] == {"K1": 1, "K8": 2}
    rij = catalog.entry("open-nzb")
    assert rij is not None and rij["access_class"] == "K1" and rij["lifecycle"] == "ontdekt"
    assert rij["provenance"]["license"] == "MIT" and rij["provenance"]["sha256"] == "a" * 64
    assert catalog.entry("gesloten")["access_class"] == "K8"  # type: ignore[index]
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='discovery.catalog_load'") == 1
    assert [e["id"] for e in catalog.entries(access_class="K1")] == ["open-nzb"]


def test_lager_vertrouwen_overschrijft_niet_en_verdwenen_regel_blijft_staan(db: Any) -> None:
    catalog.store(catalog.parse(tekst(regel(), regel("tweede"), naam="kanaal-a")), trust="kanaal", actor="test")
    uit = catalog.store(catalog.parse(tekst(regel(access={"kind": "self_hosted"}), naam="eigen")),
                        trust="beheerder", actor="test")
    assert uit["skipped"] == ["open-nzb"] and uit["loaded"] == 0
    assert catalog.entry("open-nzb")["catalog"] == "kanaal-a"  # type: ignore[index]

    # nieuwe versie van dezelfde catalogus: herclassificatie, en de verdwenen regel wordt niet gewist
    catalog.store(catalog.parse(tekst(regel(access={"kind": "paid"}), naam="kanaal-a")), trust="kanaal", actor="test")
    assert catalog.entry("open-nzb")["access_class"] == "K4"  # type: ignore[index]
    tweede = catalog.entry("tweede")
    assert tweede is not None and tweede["present"] is False
    assert db.scalar("SELECT count(*) FROM discovery_state") == 2
