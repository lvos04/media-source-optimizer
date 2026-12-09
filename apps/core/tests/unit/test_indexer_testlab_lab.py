"""Proeft de MOCK kwaadaardige indexersimulator (S8-1): elk scenario is oproepbaar en doet wat het belooft."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "apps" / "mocks"))

from msomocks import indexer_lab as lab
from msomocks import indexer_vectors as vec


@pytest.fixture
def client():
    app = lab.create_app(timeout_s=0.01, max_stroom_mib=1)
    with TestClient(app, follow_redirects=False) as c:
        c.app = app
        yield c


def test_elk_scenario_is_oproepbaar(client):
    lijst = client.get("/").json()
    assert lijst["mock"] is True
    dreigingen = {s["dreiging"] for s in lijst["scenarios"]}
    assert {"T §4.1", "T §4.2", "T §4.3", "T §4.4", "T §4.5", "T §4.6", "T §4.7", "T §4.16", "T §4.17"} <= dreigingen
    for s in lijst["scenarios"]:
        if s["naam"] == "redirect_octaal":
            continue  # zie test_octaal_adres_wordt_al_door_httpx_geweigerd
        pad = s["pad"].replace("s=2", "s=0").replace("mib=17", "mib=1")
        assert client.get(pad).status_code != 404, s["naam"]


def test_octaal_adres_wordt_al_door_httpx_geweigerd(client):
    # httpx leest de Location-kop ook zonder te volgen en weigert de octale schrijfwijze: de engine moet deze
    # uitzondering als weigering behandelen, niet als crash
    with pytest.raises(httpx.RemoteProtocolError):
        client.get("/redirect/doel/octaal")


@pytest.mark.parametrize("naam", sorted(set(lab.DOELEN) - {"octaal"}))
def test_redirect_naar_verboden_doel(client, naam):
    r = client.get(f"/redirect/doel/{naam}")
    assert r.status_code == 302 and r.headers["location"] == lab.DOELEN[naam]


def test_redirect_naar_link_local_en_metadata(client):
    assert client.get("/redirect/doel/metadata").headers["location"].startswith("http://169.254.169.254/")
    assert client.get("/redirect/doel/linklocal").headers["location"].startswith("http://169.254.")


def test_keten_kring_en_downgrade(client):
    stappen, pad = 0, "/redirect/keten/4"
    while (r := client.get(pad)).status_code == 302:
        stappen, pad = stappen + 1, r.headers["location"]
    assert stappen == 4 and r.content.startswith(b"d8:announce")
    assert client.get("/redirect/kring/a").headers["location"] == "/redirect/kring/b"
    assert client.get("/redirect/kring/b").headers["location"] == "/redirect/kring/a"
    assert client.get("/redirect/downgrade").headers["location"].startswith("http://")


def test_andere_host_legt_lekken_vast(client):
    assert (
        client.get("/redirect/anderehost?apikey=geheim").headers["location"] == "http://ander.testlab.invalid/ontvangen"
    )
    assert "apikey=geheim" in client.get("/redirect/anderehost?apikey=geheim&echo=1").headers["location"]
    client.get("/ontvangen")
    client.get("/ontvangen?apikey=geheim", headers={"X-Api-Key": "geheim", "Cookie": "sessie=1"})
    schoon, lek = client.app.state.lekken
    assert not any(schoon.values())
    assert lek == {"apikey_in_query": True, "authorization": False, "x-api-key": True, "cookie": True}


def test_sleutel_komt_nooit_in_de_telling(client):
    client.get("/storing/500?apikey=geheim&q=x")
    assert client.app.state.calls[-1]["params"] == {"q": "x"}
    assert "geheim" not in str(client.get("/_lab/tellers").json())


def test_storingen_en_telling(client):
    assert client.get("/storing/500").status_code == 500
    assert client.get("/storing/503").status_code == 503
    assert client.get("/storing/auth").status_code == 401 and b'code="100"' in client.get("/storing/auth").content
    r = client.get("/storing/429")
    assert r.status_code == 429 and r.headers["retry-after"] == "7"
    r = client.get("/storing/quota")
    assert r.status_code == 429 and r.headers["retry-after"] == "86400" and b"Daily" in r.content
    assert client.get("/storing/challenge").status_code == 403
    assert client.get("/timeout").status_code == 504
    for _ in range(4):
        client.get("/storing/500")
    assert client.get("/_lab/tellers").json()["tellers"]["/storing/500"] == 5


def test_vectoren_over_http(client):
    r = client.get("/vector/xml/xxe_bestand.xml")
    assert r.content == vec.OP_PAD["xml/xxe_bestand.xml"].maak() and "xml" in r.headers["content-type"]
    assert client.get("/vector/bestaat/niet").status_code == 404
    # rauw lezen: de testclient mag de bom niet zelf uitpakken
    with client.stream("GET", "/vector/gzip/bom.xml.gz") as r:
        rauw = b"".join(r.iter_raw())
        assert r.headers["content-encoding"] == "gzip"
    assert len(rauw) < 256 * 1024 and rauw[:2] == b"\x1f\x8b"


def test_stroom_is_begrensd_in_de_test(client):
    with client.stream("GET", "/stroom/oneindig") as r:
        totaal = sum(len(b) for b in r.iter_bytes())
    assert 1024 * 1024 <= totaal < 2 * 1024 * 1024


def test_rebinding_resolver():
    r = lab.RebindResolver()
    assert r("rebind.testlab.invalid") == ["203.0.113.10"]
    assert r("rebind.testlab.invalid") == ["127.0.0.1"]
    assert r("rebind.testlab.invalid") == ["127.0.0.1"]
    assert r("gemengd.testlab.invalid") == ["203.0.113.10", "10.0.0.5"]
    assert r.vragen.count("rebind.testlab.invalid") == 3
    with pytest.raises(KeyError):
        r("onbekend.testlab.invalid")


def test_rebinding_over_http(client):
    eerste = client.get("/dns/rebind-meta.testlab.invalid").json()["adressen"]
    tweede = client.get("/dns/rebind-meta.testlab.invalid").json()["adressen"]
    assert (eerste, tweede) == (["203.0.113.10"], ["169.254.169.254"])
    assert client.get("/dns/onbekend.testlab.invalid").status_code == 404


def test_kring_zonder_terugroep_legt_de_kringkop_vast(client):
    r = client.get("/kring/api?t=search&q=mock&apikey=geheim", headers={"X-MSO-Trace": "abc"})
    assert r.status_code == 200 and b"<item>" in r.content
    assert client.app.state.calls[-1]["trace"] == "abc" and client.app.state.terugroepen == []


def test_kring_vraagt_begrensd_terug():
    # terugroep naar een gesloten loopbackpoort: de poging wordt vastgelegd, zonder kringkop, hooguit 2 keer
    app = lab.create_app(terugroep="http://127.0.0.1:9/api", max_terugroepen=2)
    with TestClient(app) as c:
        for _ in range(4):
            assert c.get("/kring/api?q=mock&apikey=geheim", headers={"X-MSO-Trace": "abc"}).status_code == 200
    assert len(app.state.terugroepen) == 2
    assert all(p["trace_ontvangen"] == "abc" and "fout" in p for p in app.state.terugroepen)
