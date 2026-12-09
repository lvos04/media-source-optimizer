"""Proeft de MOCK indexerfarm (S8-2): N indexers, vijf soorten antwoorden, deterministisch en instelbaar gedrag."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import pytest
from defusedxml import ElementTree as DET
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "mocks"))

from msomocks import indexer_farm as farm


def maak(**kw):
    kw = {"count": 10, "mix": "ok=1", "traag_s": 0, "timeout_s": 0} | kw
    app = farm.create_app(**kw)
    return app, TestClient(app)


@pytest.mark.parametrize("n", farm.SCHALEN)
def test_schalen_en_verdeling(n):
    lijst = farm.verdeel(n)
    assert len(lijst) == n and lijst == farm.verdeel(n) and set(lijst) <= set(farm.GEDRAG)
    assert Counter(lijst)["ok"] == round(n * 0.7)
    app, c = maak(count=n, mix=farm.STANDAARD_MIX)
    cat = c.get("/_farm").json()
    assert cat["mock"] is True and len(cat["indexers"]) == n
    assert {i["soort"] for i in cat["indexers"]} == set(farm.SOORTEN)
    assert c.get(f"/idx/{n + 1}/api").status_code == 404


def test_verdeling_volgt_seed_en_weigert_onzin():
    assert farm.verdeel(100, seed=1) != farm.verdeel(100, seed=2)
    assert Counter(farm.verdeel(100, seed=1)) == Counter(farm.verdeel(100, seed=2))
    assert farm.verdeel(7, "traag=1") == ["traag"] * 7
    for onzin in ("bestaatniet=1", "ok=0", "ok=-1,traag=2"):
        with pytest.raises(ValueError):
            farm.verdeel(10, onzin)


def test_vijf_soorten_antwoorden():
    app, c = maak()
    # 1 newznab, 2 torznab, 3 rss, 4 json, 5 html
    assert c.get("/idx/1/api?t=caps").status_code == 200
    assert b'code="100"' in c.get("/idx/1/api?t=search&apikey=fout").content
    nz = DET.fromstring(c.get("/idx/1/api?t=search&apikey=farm-key").content).findall("./channel/item")
    tz = c.get("/idx/2/api?t=search&apikey=farm-key").content
    rss = DET.fromstring(c.get("/idx/3/rss").content).findall("./channel/item")
    js = c.get("/idx/4/json").json()
    ht = c.get("/idx/5/html").text
    assert len(nz) >= 3 and b"torznab" in tz and len(rss) >= 3
    assert js["mock"] is True and js["total"] == len(js["results"]) >= 3
    assert ht.count('<tr class="release">') >= 3
    assert c.get("/idx/3/api").status_code == 404
    # downloadlinks werken en geven het juiste soort bestand
    assert c.get(nz[0].findtext("link")).content.startswith(b"<?xml")
    assert c.get(rss[0].findtext("link")).content.startswith(b"d8:announce")
    assert c.get(js["results"][0]["link"]).content.startswith(b"d8:announce")
    # zoeken filtert
    assert c.get("/idx/4/json?q=bestaat-niet-xyz").json()["results"] == []
    assert all("dune" in r["title"].lower() for r in c.get("/idx/4/json?q=dune").json()["results"])


def test_cardigann_definitie_past_bij_het_html_antwoord():
    yaml = pytest.importorskip("yaml")
    app, c = maak()
    d = yaml.safe_load(c.get("/idx/5/definition.yml").text)
    assert d["id"] == "mso-testlab-html-5" and d["links"] == ["http://testserver/idx/5/"]
    assert d["search"]["rows"]["selector"] == "tr.release" and 'class="release"' in c.get("/idx/5/html").text
    assert c.get("/idx/4/definition.yml").status_code == 404
    assert app.state.verzoeken[5] == 1  # de definitie ophalen telt niet als zoekverzoek


def test_deterministisch_per_seed():
    a = maak(seed=3)[1].get("/idx/4/json").json()
    b = maak(seed=3)[1].get("/idx/4/json").json()
    c = maak(seed=4)[1].get("/idx/4/json").json()
    assert a == b and a != c


def test_gedrag_per_indexer():
    app, c = maak(quota=2, storend_elke=3, retry_after=9, groot_items=300)
    g = app.state.gedrag
    g[3], g[4], g[5], g[8], g[9], g[10], g[6] = "storend", "ratelimit", "quota", "fout500", "misvormd", "groot", "traag"
    assert [c.get("/idx/3/rss").status_code for _ in range(6)] == [200, 200, 503, 200, 200, 503]
    antw = [c.get("/idx/4/json") for _ in range(4)]
    assert [r.status_code for r in antw] == [200, 429, 200, 429] and antw[1].headers["retry-after"] == "9"
    antw = [c.get("/idx/5/html") for _ in range(4)]
    assert [r.status_code for r in antw] == [200, 200, 429, 429] and antw[3].headers["retry-after"] == "86400"
    assert c.get("/idx/8/rss").status_code == 500
    with pytest.raises(json.JSONDecodeError):
        json.loads(c.get("/idx/9/json").content)
    assert c.get("/idx/10/html").text.count('<tr class="release">') == 300
    assert c.get("/idx/6/api?t=search&apikey=farm-key").status_code == 200
    t = c.get("/_farm/tellers").json()
    assert t["per_indexer"]["3"] == 6 and t["totaal"] == 18
    assert t["per_status"] == {"200": 11, "429": 4, "500": 1, "503": 2}
