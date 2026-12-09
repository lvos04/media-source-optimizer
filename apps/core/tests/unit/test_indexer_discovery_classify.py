"""Toegangsklassen K1–K8 (architectuur §5.2): precies één klasse per regel, bij twijfel de strengste. Zuiver."""

from __future__ import annotations

from typing import Any

import pytest

from mso.features.discovery.classify import ALLOWED_LICENSES, CLASSES, COST_KIND, STRICTNESS, classify, public_address

PROV = {"source": "eigen/voorbeeld", "version": "1", "retrieved": "2026-12-01", "license": "MIT",
        "sha256": "a" * 64, "modified": False}


def regel(access: dict[str, Any], *, url: str = "https://bron.example.org", **prov: Any) -> dict[str, Any]:
    return {"id": "bron", "url": url, "access": access, "provenance": {**PROV, **prov}}


@pytest.mark.parametrize(("access", "klasse"), [
    ({"kind": "open"}, "K1"),
    ({"kind": "free_account"}, "K2"),
    ({"kind": "free_limited"}, "K3"),
    ({"kind": "freemium"}, "K3"),
    ({"kind": "paid"}, "K4"),
    ({"kind": "invite"}, "K5"),
    ({"kind": "private"}, "K6"),
    ({}, "K8"),  # toegang onbekend
    # tegenstrijdige opgave: de strengste wint
    ({"kind": "open", "api_key": True}, "K2"),
    ({"kind": "open", "account": True, "daily_quota": 100}, "K3"),
    ({"kind": "free_account", "paid": True}, "K4"),
    ({"kind": "paid", "invite_only": True}, "K5"),
    ({"kind": "invite", "seed_obligation": True}, "K6"),
    ({"kind": "open", "ratio_required": True}, "K6"),
    ({"kind": "open", "challenge": True}, "K8"),
    ({"kind": "open", "automation_forbidden": True}, "K8"),
    ({"kind": "private", "security_concern": "verspreidt nep-releases"}, "K8"),
])
def test_een_klasse_en_de_strengste_wint(access: dict[str, Any], klasse: str) -> None:
    cls, reden = classify(regel(access), trust="meegeleverd")
    assert cls == klasse and reden


def test_open_bron_met_alleen_een_limiet_blijft_open() -> None:
    assert classify(regel({"kind": "open", "daily_quota": 50}), trust="kanaal")[0] == "K1"


@pytest.mark.parametrize("prov", [
    {"license": None}, {"license": ""}, {"sha256": None}, {"source": None}, {"retrieved": None}, {"modified": None},
    {"license": "GPL-2.0-only"},  # niet te verenigen met GPL-3.0
    {"license": "Proprietary"},
    {"source": "Jackett/src/Definitions/x.yml"},  # licentie van het project niet nagelezen: geen bundeling
    {"source": "Prowlarr/Indexers"},
])
def test_onbekende_herkomst_of_licentie_is_geblokkeerd(prov: dict[str, Any]) -> None:
    assert classify(regel({"kind": "open"}, **prov), trust="meegeleverd")[0] == "K8"


@pytest.mark.parametrize("url", [
    "http://192.168.1.10:9117", "http://10.0.0.5", "http://127.0.0.1:8080", "http://169.254.169.254/latest",
    "http://[::1]/", "http://localhost/api", "http://nas/api", "http://spotweb.lan", "ftp://bron.example.org",
    "https://gebruiker:wachtwoord@bron.example.org", "geen-url",
])
def test_catalogusbron_mag_alleen_naar_een_publiek_adres(url: str) -> None:
    assert public_address(url)
    assert classify(regel({"kind": "open"}, url=url), trust="kanaal")[0] == "K8"


def test_eigen_beheer_alleen_op_adres_van_de_beheerder() -> None:
    lan = regel({"kind": "self_hosted"}, url="http://192.168.1.10:8080")
    assert classify(lan, trust="beheerder")[0] == "K7"
    assert classify(lan, trust="kanaal")[0] == "K8"
    assert classify(lan, trust="meegeleverd")[0] == "K8"
    # ook voor de beheerder geen inloggegevens in het adres
    assert classify(regel({"kind": "self_hosted"}, url="http://a:b@192.168.1.10"), trust="beheerder")[0] == "K8"


def test_tabellen_dekken_alle_acht_klassen() -> None:
    acht = {f"K{n}" for n in range(1, 9)}
    assert set(CLASSES) == set(STRICTNESS) == set(COST_KIND) == acht
    assert STRICTNESS[-1] == "K8"
    # indexerkosten: gratis is K1, K2, K3 en K7; betaald alleen K4 (architectuur §13)
    assert {k for k, v in COST_KIND.items() if v == "gratis"} == {"K1", "K2", "K3", "K7"}
    assert {k for k, v in COST_KIND.items() if v == "betaald"} == {"K4"}
    assert "GPL-2.0-only" not in ALLOWED_LICENSES and "GPL-3.0-only" in ALLOWED_LICENSES
