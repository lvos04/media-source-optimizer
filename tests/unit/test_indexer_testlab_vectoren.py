"""Bewaakt de MOCK-testvectoren (S8-3): bestanden gelijk aan de bron, en elke vector doet wat hij belooft."""

from __future__ import annotations

import hashlib
import json
import sys
import zlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "apps" / "mocks"))

from msomocks import indexer_vectors as vec  # noqa: E402

MAP = REPO / "tests" / "vectoren" / "ie"


def test_bestanden_gelijk_aan_de_bron():
    manifest = json.loads((MAP / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == vec.manifest(), "genereer opnieuw: python -m msomocks.indexer_vectors tests/vectoren/ie"
    assert "MOCK/FIXTURE" in manifest["_uitleg"]
    for regel in manifest["vectoren"]:
        data = (MAP / regel["bestand"]).read_bytes()
        if "sha256" in regel:
            assert hashlib.sha256(data).hexdigest() == regel["sha256"], regel["bestand"]
    op_schijf = {p.relative_to(MAP).as_posix() for p in MAP.rglob("*") if p.is_file()} - {"manifest.json"}
    assert op_schijf == set(vec.OP_PAD)


def test_generator_is_deterministisch():
    assert vec.manifest() == vec.manifest()
    assert all(v.maak() == v.maak() for v in vec.VECTORS if not v.uitgepakt)


def test_elk_formaat_en_elke_dreiging_gedekt():
    assert {v.formaat for v in vec.VECTORS} == {"xml", "gzip", "json", "html", "yaml", "torrent", "nzb"}
    assert {"T §4.1", "T §4.4", "T §4.5", "T §4.6", "T §4.7", "T §4.12"} <= {v.dreiging for v in vec.VECTORS}


@pytest.mark.parametrize(
    "pad", [v.pad for v in vec.VECTORS if v.dreiging == "T §4.4" or "lach" in v.pad or "kwadr" in v.pad]
)
def test_xml_aanvallen_worden_door_defusedxml_geweigerd(pad):
    from defusedxml import ElementTree as DET
    from defusedxml.common import DefusedXmlException

    data = (MAP / pad).read_bytes()
    if pad == "xml/xinclude.xml":  # ontleedt gewoon; het gevaar zit in het uitvoeren van de include
        assert b"XInclude" in data and b"file:///etc/passwd" in data
        return
    with pytest.raises(DefusedXmlException):
        DET.fromstring(data, forbid_dtd=True)


def test_gzip_bom_is_klein_en_pakt_groot_uit():
    data = (MAP / "gzip/bom.xml.gz").read_bytes()
    assert len(data) < 256 * 1024
    d = zlib.decompressobj(wbits=31)
    uitgepakt, rest = 0, data
    while rest:  # gestreamd tellen: de bom komt nooit in één stuk in het geheugen
        uitgepakt += len(d.decompress(rest, 1024 * 1024))
        rest = d.unconsumed_tail
    assert uitgepakt == vec.GZIP_BOM_BYTES == 64 * 1024 * 1024


def test_diepe_nesting_breekt_een_gewone_json_lezer():
    with pytest.raises(RecursionError):
        json.loads((MAP / "json/diep.json").read_bytes())


def test_bestanden_dragen_de_beloofde_inhoud():
    assert b"2:..2:.." in (MAP / "torrent/padtraversal.torrent").read_bytes()
    assert b"l0:3:etc" in (MAP / "torrent/absoluut_pad.torrent").read_bytes()
    assert b".mkv.exe" in (MAP / "torrent/uitvoerbaar.torrent").read_bytes()
    assert b".mkv.exe" in (MAP / "nzb/uitvoerbaar.nzb").read_bytes()
    assert (MAP / "nzb/html_ipv_nzb.nzb").read_bytes().startswith(b"<!doctype html>")
    assert not (MAP / "torrent/beschadigd.torrent").read_bytes().endswith(b"ee")
    assert vec.METADATA.encode() in (MAP / "xml/interne_link.xml").read_bytes()


def test_yaml_definities():
    yaml = pytest.importorskip("yaml")
    geldig = yaml.safe_load((MAP / "yaml/def_geldig.yaml").read_text())
    assert (
        geldig["links"] == ["https://indexer.testlab.invalid/"] and "MOCK" in (MAP / "yaml/def_geldig.yaml").read_text()
    )
    for kapot in ("def_objecttag", "def_ongeldig"):
        with pytest.raises(yaml.YAMLError):
            yaml.safe_load((MAP / f"yaml/{kapot}.yaml").read_text())
    # verdacht maar syntactisch geldig: het weigeren is werk van het schema (S3), niet van de YAML-lezer
    for naam in (
        "sjabloon_functie",
        "lus",
        "vreemde_host",
        "regex_catastrofaal",
        "te_veel_velden",
        "challenge",
        "onbekend_veld",
        "script",
        "http_adres",
        "intern_adres",
        "naamkaping",
    ):
        assert isinstance(yaml.safe_load((MAP / f"yaml/def_{naam}.yaml").read_text()), dict), naam
    assert isinstance(yaml.safe_load((MAP / "yaml/def_geen_mapping.yaml").read_text()), list)
    assert len(yaml.safe_load((MAP / "yaml/def_te_veel_velden.yaml").read_text())["search"]["fields"]) > 5000
    assert yaml.safe_load((MAP / "yaml/def_vreemde_host.yaml").read_text())["search"]["paths"][0]["path"].startswith(
        "https://kwaad.testlab.invalid/"
    )
