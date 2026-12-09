"""Inventaris van de Prowlarr-overstap zonder database: wat er uit een antwoord wordt overgenomen en vooral wat niet.

LET OP: de Prowlarr hier is een MOCK (``httpx.MockTransport``); er gaat niets het netwerk op."""

from __future__ import annotations

import json
import socket
from typing import Any

import httpx
import pytest

from mso.features.prowlarr_migration import inventory

KEY = "PROWLARRKEY-0123456789abcdef"  # synthetisch; gitleaks:allow


def reply(status: int, doc: Any) -> httpx.Response:
    """MOCK-antwoord als stroom, zoals van een echte verbinding (de ophaallaag leest gestreamd)."""
    return httpx.Response(status, content=iter([json.dumps(doc).encode()]))


@pytest.fixture(autouse=True)
def dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.7", port))])


def reader(monkeypatch: pytest.MonkeyPatch, handler: Any) -> inventory.Reader:
    monkeypatch.setattr(inventory, "TRANSPORT", httpx.MockTransport(handler))
    return inventory.Reader("http://prowlarr.example:9696", KEY)


def test_adres_zonder_geheimen() -> None:
    assert inventory.clean_url("https://Indexer.example/") == ("https://indexer.example", False)
    assert inventory.clean_url("https://gebruiker:geheim@indexer.example/api?apikey=abc") == (
        "https://indexer.example", True)
    assert inventory.clean_url("https://t.example/a1b2c3d4e5f6a7b8c9d0e1f2/announce") == ("https://t.example", True)
    assert inventory.clean_url("ftp://indexer.example") == ("", False)
    assert inventory.clean_url("geen adres") == ("", False)


def test_velden_alleen_namen_van_geheimen_nooit_waarden() -> None:
    out = inventory._fields({"fields": [
        {"name": "baseUrl", "value": "https://i.example"}, {"name": "apiKey", "value": "GEHEIM-1"},
        {"name": "cookie", "value": "GEHEIM-2"}, {"name": "password", "value": ""},
        {"name": "baseSettings.queryLimit", "value": 50}, {"name": "baseSettings.grabLimit", "value": "GEHEIM-3"},
        {"name": "vrij<script>", "value": "GEHEIM-4"}, {"name": "onbekendVeld", "value": "GEHEIM-5"},
        {"name": "captchaToken", "value": "GEHEIM-6"}]})
    assert out["auth_fields"] == ["apiKey", "cookie", "captchaToken"] and out["captcha"] is True
    assert out["settings"] == {"queryLimit": 50}
    assert "GEHEIM" not in json.dumps(out)


def test_lezer_kent_alleen_get_en_lekt_de_sleutel_niet(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/tag"):
            raise httpx.ConnectError(f"verbinding mislukt met sleutel {KEY}")
        return reply(200, {"version": "1"})

    r = reader(monkeypatch, handler)
    assert r.get("system/status") == {"version": "1"}
    assert seen[0].method == "GET" and seen[0].headers["X-Api-Key"] == KEY and KEY not in str(seen[0].url)
    with pytest.raises(inventory.ProwlarrUnavailable) as exc:
        r.get("tag")
    assert KEY not in str(exc.value) and KEY not in repr(r)
    assert not [name for name in dir(r) if name in ("post", "put", "delete", "patch", "request")]


def test_inventaris_leest_optionele_routes_tolerant(monkeypatch: pytest.MonkeyPatch) -> None:
    docs: dict[str, Any] = {
        "system/status": {"version": "1.2.3"}, "tag": [{"id": 1, "label": "Anime"}],
        "indexer": [{"id": 9, "name": "Naam\x00met\x1fstuurtekens" + "x" * 300, "implementation": "Newznab",
                     "protocol": "usenet", "privacy": "public", "enable": True, "tags": [1, "fout"],
                     "fields": [{"name": "baseUrl", "value": "https://i.example"}]}, "geen-object"],
        "applications": [{"name": "Radarr", "syncLevel": "addOnly", "fields": [{"name": "apiKey",
                                                                                 "value": "FORK-GEHEIM"}]}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        return reply(200, docs[path]) if path in docs else reply(404, {})

    r = reader(monkeypatch, handler)
    inv = inventory.collect(r)
    assert inv["version"] == "1.2.3" and len(inv["indexers"]) == 1
    idx = inv["indexers"][0]
    assert len(idx["name"]) == 120 and "\x00" not in idx["name"] and idx["scopes"] == ["anime"]
    assert inv["applications"] == [{"name": "Radarr", "implementation": "", "sync_level": "addOnly"}]
    assert sorted(inv["niet_beschikbaar"]) == ["downloadclient", "indexerproxy", "indexerstats", "indexerstatus"]
    assert "FORK-GEHEIM" not in json.dumps(inv)
    assert inventory.syncing_applications(r) == ["Radarr"]
