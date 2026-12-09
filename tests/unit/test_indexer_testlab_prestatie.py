"""Proeft het schaalbaarheidsharnas (S8-4) op de kleinste schaal: het meet echt en telt eerlijk."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "stack"))

import ie_prestatie as proef  # noqa: E402


def test_percentiel():
    assert proef.percentiel([], 95) == 0.0
    assert proef.percentiel([5.0], 50) == 5.0
    waarden = [float(n) for n in range(1, 101)]
    assert proef.percentiel(waarden, 50) == 50.0 and proef.percentiel(waarden, 95) == 95.0
    assert proef.percentiel(waarden, 100) == 100.0


def test_meting_op_kleine_schaal_telt_en_meet(tmp_path):
    mix = "ok=5,traag=1,timeout=1,fout500=1,misvormd=1,quota=1"
    m = proef.meet_schaal(
        10,
        vragen=("dune", "bestaat-niet-xyz"),
        herhalingen=1,
        timeout_s=0.3,
        mix=mix,
        faults={"traag_s": 0.05, "quota": 1},
    )
    assert m["indexers"] == m["bronnen_per_vraag"] == 10 and m["zoekvragen"] == 2
    # telling bij de aanroeper en bij de simulator komen overeen
    assert m["uitgaande_verzoeken"] == m["ontvangen_door_farm"] == 20 == sum(m["statussen"].values())
    s = m["statussen"]
    assert s["timeout"] == 2 and s["error"] == 2 and s["parse_error"] == 2 and s["quota_exhausted"] == 1
    assert s["ok"] >= 1 and s["empty"] >= 1
    # gemeten, niet verzonnen: de hangende bron bepaalt p95 en de zoekvraagtijd
    assert 0 < m["verzoek_p50_ms"] <= m["verzoek_p95_ms"]
    assert m["verzoek_p95_ms"] >= 250 and m["vraag_p50_ms"] >= 250
    assert m["duur_s"] > 0 and m["doorvoer_verzoeken_per_s"] > 0 and m["piek_heap_proef_mib"] > 0
    if sys.platform == "linux":
        assert m["piek_rss_farm_mib"] > 1
    md = proef.rapport_md(
        {"metingen": [m], "gemeten_op": "x", "zoeker": "referentie", "python": "x", "platform": "x", "cpus": 1}
    )
    assert "NIET GEVALIDEERD" in md and f"| 10 | 10 | 20 / 20 | {m['verzoek_p50_ms']} / {m['verzoek_p95_ms']} |" in md


def test_geen_vaste_meetgetallen_in_het_harnas():
    """Elke waarde in het resultaat van meet_schaal komt uit een naam of berekening, nooit uit een getal in de bron."""
    boom = ast.parse((REPO / "tests" / "stack" / "ie_prestatie.py").read_text(encoding="utf-8"))
    functie = next(n for n in ast.walk(boom) if isinstance(n, ast.FunctionDef) and n.name == "meet_schaal")
    resultaat = next(n.value for n in ast.walk(functie) if isinstance(n, ast.Return) and isinstance(n.value, ast.Dict))
    vast = [k.value for k, v in zip(resultaat.keys, resultaat.values, strict=True) if isinstance(v, ast.Constant)]
    assert vast == []
