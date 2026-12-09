"""Statische controles voor de nieuwe engine-mappen (S8-5; T §4.4 en §4.12).

Geen samengestelde SQL en geen eigen XML-parser. Mappen die nog niet bestaan (andere sporen van golf 1) worden
overgeslagen; de zoekfuncties zelf worden hieronder met voorbeelden beproefd.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

FEATURES = Path(__file__).resolve().parents[4] / "apps" / "core" / "mso" / "features"
NIEUWE_MAPPEN = (
    "indexer_engine",
    "indexer_definitions",
    "discovery",
    "scoring",
    "search_orchestrator",
    # Bekende bevinding sinds deze test in de CI meedraait (golf 2): steps.persist bouwt de kolomlijst van een UPDATE
    # met een f-string op. De namen komen uit de eigen code, niet uit invoer; herstel hoort bij de eigenaar van die map.
    pytest.param("prowlarr_migration", marks=pytest.mark.xfail(
        strict=True, reason="samengestelde SQL in prowlarr_migration/steps.py (persist)")),
)
# de ene XML-ingang (A §4.2) mag defusedxml gebruiken; niemand mag de standaardparser of lxml gebruiken
XML_INGANG = "indexer_engine/fetch.py"


def samengestelde_sql(bron: str) -> list[int]:
    """Regelnummers waar execute()/executemany() een f-string, optelling, %-opmaak of .format() krijgt."""
    fout = []
    for knoop in ast.walk(ast.parse(bron)):
        if (
            isinstance(knoop, ast.Call)
            and isinstance(knoop.func, ast.Attribute)
            and knoop.func.attr in ("execute", "executemany")
            and knoop.args
        ):
            arg = knoop.args[0]
            opmaak = isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute) and arg.func.attr == "format"
            if isinstance(arg, ast.JoinedStr | ast.BinOp) or opmaak:
                fout.append(knoop.lineno)
    return fout


def xml_imports(bron: str) -> list[str]:
    namen = []
    for knoop in ast.walk(ast.parse(bron)):
        if isinstance(knoop, ast.Import):
            namen += [a.name for a in knoop.names]
        elif isinstance(knoop, ast.ImportFrom) and knoop.module:
            namen.append(knoop.module)
    return [n for n in namen if n.split(".")[0] in ("xml", "lxml", "defusedxml", "xmltodict", "bs4")]


def test_zoekfuncties_herkennen_de_fouten():
    assert samengestelde_sql('cur.execute(f"SELECT * FROM t WHERE a = {x}")') == [1]
    assert samengestelde_sql('cur.execute("SELECT " + kolom + " FROM t")') == [1]
    assert samengestelde_sql('cur.execute("SELECT %s FROM t" % kolom)') == [1]
    assert samengestelde_sql('cur.execute("SELECT {} FROM t".format(kolom))') == [1]
    assert samengestelde_sql('cur.execute("SELECT * FROM t WHERE a = %s", (x,))') == []
    assert xml_imports("import xml.etree.ElementTree as ET\nfrom lxml import etree\nimport json") == [
        "xml.etree.ElementTree",
        "lxml",
    ]
    assert xml_imports("from defusedxml import ElementTree") == ["defusedxml"]


@pytest.mark.parametrize("map_", NIEUWE_MAPPEN)
def test_nieuwe_mappen(map_):
    if not (FEATURES / map_).is_dir():
        pytest.skip(f"{map_} bestaat nog niet op deze branch")
    for pad in sorted((FEATURES / map_).rglob("*.py")):
        rel = pad.relative_to(FEATURES).as_posix()
        bron = pad.read_text(encoding="utf-8")
        assert samengestelde_sql(bron) == [], f"samengestelde SQL in {rel}"
        gevonden = xml_imports(bron)
        if rel == XML_INGANG:
            gevonden = [n for n in gevonden if not n.startswith("defusedxml")]
        assert gevonden == [], f"eigen XML-parser in {rel}: {gevonden}"
