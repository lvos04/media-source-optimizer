"""Lader en schema van de veilige Cardigann-subset (dreigingsmodel §4.5 en §4.6): de YAML-vectoren van het
testlab (S8), de aliasbom, en eigenschappentests met willekeurige en verminkte definities. Zonder database."""

from __future__ import annotations

import ast
import json
import random
import time
from pathlib import Path

import pytest

from mso.features.indexer_definitions import parser as P
from mso.features.indexer_definitions.parser import DefinitionRejected

VECTOREN = Path(__file__).resolve().parents[4] / "tests" / "vectoren" / "ie"
MANIFEST = [v for v in json.loads((VECTOREN / "manifest.json").read_text(encoding="utf-8"))["vectoren"]
            if v["formaat"] == "yaml"]
GELDIG = (VECTOREN / "yaml" / "def_geldig.yaml").read_bytes()
# De juiste reden per vector: een weigering om de verkeerde reden zou een gat kunnen verbergen.
REDEN = {
    "diep.yaml": "te_diep", "alias_bom.yaml": "alias", "def_objecttag.yaml": "objecttag",
    "def_sjabloon_functie.yaml": "sjabloon", "def_lus.yaml": "sjabloon", "def_vreemde_host.yaml": "vreemde_host",
    "def_regex_catastrofaal.yaml": "regex", "def_te_veel_velden.yaml": "te_groot", "def_challenge.yaml": "challenge",
    "def_onbekend_veld.yaml": "script", "def_script.yaml": "script", "def_http_adres.yaml": "adres",
    "def_intern_adres.yaml": "adres", "def_naamkaping.yaml": "vreemde_host", "def_ongeldig.yaml": "ongeldige_yaml",
    "def_geen_mapping.yaml": "geen_mapping",
}


def reden(data: bytes | str, **kw: str) -> str:
    with pytest.raises(DefinitionRejected) as fout:
        P.parse(data, **kw)
    assert fout.value.reason in P.REASONS
    return fout.value.reason


def met(oud: str, nieuw: str) -> bytes:
    tekst = GELDIG.decode()
    assert oud in tekst
    return tekst.replace(oud, nieuw).encode()


# ------------------------------------------------------------------ de vectoren van S8
def test_het_manifest_bevat_de_verwachte_yaml_vectoren() -> None:
    namen = {Path(v["bestand"]).name for v in MANIFEST}
    assert namen == set(REDEN) | {"def_geldig.yaml"}
    assert sum(v["verwacht"] == "aanvaard" for v in MANIFEST) == 1
    assert sum(Path(v["bestand"]).name.startswith("def_") for v in MANIFEST) == 15


@pytest.mark.parametrize("vector", MANIFEST, ids=lambda v: Path(v["bestand"]).name)
def test_yaml_vector(vector: dict) -> None:
    data = (VECTOREN / vector["bestand"]).read_bytes()
    start = time.perf_counter()
    if vector["verwacht"] == "aanvaard":
        defn = P.parse(data)
        assert defn.id == "mso-testlab-html" and defn.hosts == {"indexer.testlab.invalid"}
        assert defn.sha256 == vector["sha256"]
        assert dict(defn.categories) == {"films": 2040, "series": 5040}
        assert [f.name for f in defn.fields] == ["title", "download", "size", "seeders", "date", "category"]
    else:
        assert reden(data) == REDEN[Path(vector["bestand"]).name]
    assert time.perf_counter() - start < 1.0  # geweigerd zonder uitvoering en binnen de tijdgrens


def test_geen_uitvoerbare_constructie_in_de_eigen_code() -> None:
    """De lader, de interpreter en de adapter roepen geen eval/exec/compile aan en importeren geen sjabloonmotor,
    geen objectlader en geen YAML-pakket."""
    map_ = Path(P.__file__).parent
    for pad in [*map_.glob("*.py"), map_.parent / "indexer_engine" / "adapters" / "definition.py"]:
        for knoop in ast.walk(ast.parse(pad.read_text(encoding="utf-8"))):
            if isinstance(knoop, ast.Call) and isinstance(knoop.func, ast.Name):
                assert knoop.func.id not in ("eval", "exec", "compile", "__import__", "getattr"), pad.name
            namen = [a.name for a in knoop.names] if isinstance(knoop, ast.Import) else (
                [knoop.module or ""] if isinstance(knoop, ast.ImportFrom) else [])
            for naam in namen:
                assert naam.split(".")[0] not in ("yaml", "pickle", "marshal", "jinja2", "string", "subprocess",
                                                  "importlib", "ctypes", "os"), f"{naam} in {pad.name}"


# ------------------------------------------------------------------ de YAML-lezer
def test_lezer_leest_de_ondersteunde_vormen() -> None:
    tekst = ("---\n# commentaar\na:\n- 1\n- x: 2   # staart\n  y: [1, {z: 'q''r'}, []]\n- - true\n  - ~\n"
             "b: |\n  een\n   twee\n\nc: \"a\\\"b\\n\"\nd: >-\n  gevouwen\n  tekst\ne: {}\nf: http://x/y#z\ng:\n")
    assert P.load_yaml(tekst) == {
        "a": [1, {"x": 2, "y": [1, {"z": "q'r"}, []]}, [True, None]], "b": "een\n twee\n", "c": 'a"b\n',
        "d": "gevouwen tekst", "e": {}, "f": "http://x/y#z", "g": None}
    assert P.load_yaml("") is None and P.load_yaml("# niets\n") is None
    assert P.load_yaml("\ufeffa: 1\r\nb: -2\r\n") == {"a": 1, "b": -2}


@pytest.mark.parametrize(("tekst", "verwacht"), [
    ("a: &x 1\nb: *x\n", "alias"), ("a: [*x]\n", "alias"), ("a: {b: &y 1}\n", "alias"), ("- &a [1]\n- *a\n", "alias"),
    ("a: !!python/object/apply:os.system ['id']\n", "objecttag"), ("a: [!!binary x]\n", "objecttag"),
    ("!!map {a: 1}\n", "objecttag"),
    ("a: 1\na: 2\n", "ongeldige_yaml"), ("a: {b: 1, b: 2}\n", "ongeldige_yaml"), ("a: 'open\n", "ongeldige_yaml"),
    ("a: \"\\x41\"\n", "ongeldige_yaml"), ("a: [1, 2\n", "ongeldige_yaml"), ("a: 1\n  b: 2\n", "ongeldige_yaml"),
    ("a:\n\t- 1\n", "ongeldige_yaml"), ("a: 1\n---\nb: 2\n", "ongeldige_yaml"), ("? a\n: b\n", "ongeldige_yaml"),
    ("%YAML 1.1\n---\na: 1\n", "ongeldige_yaml"), ("a: [1] 2\n", "ongeldige_yaml"), ("a: \x00\n", "ongeldige_yaml"),
    ("<<: {a: 1}\n", "ongeldige_yaml"),
])
def test_lezer_weigert(tekst: str, verwacht: str) -> None:
    with pytest.raises(DefinitionRejected) as fout:
        P.load_yaml(tekst)
    assert fout.value.reason == verwacht


def test_aliasbom_en_grenzen_op_grootte_diepte_en_knopen() -> None:
    bom = "a0: &a0 [x,x,x,x,x,x,x,x,x]\n" + "".join(
        f"a{i}: &a{i} [{','.join([f'*a{i - 1}'] * 9)}]\n" for i in range(1, 10))
    start = time.perf_counter()
    assert reden(bom) == "alias"
    assert reden(b"a: " + b"[" * 5000 + b"]" * 5000) == "te_diep"
    assert reden("a:\n" + "".join(" " * (2 * i) + "- \n" for i in range(1, 40)) + " " * 80 + "- x\n") == "te_diep"
    assert reden("a: [" + ",".join(["1"] * (P.MAX_NODES + 5)) + "]\n") == "te_veel_knopen"
    assert reden(b"a: 1\n" + b"#" * P.MAX_BYTES) == "te_groot"
    assert reden(b"\xff\xfe") == "ongeldige_yaml"
    assert time.perf_counter() - start < 1.0
    # 5000 velden in een klein bestand: geweigerd op het aantal, niet alleen op de grootte
    velden = "".join(f"    f{i}: {{selector: a}}\n" for i in range(60))
    assert reden(met("    category:\n      selector: td.cat\n", velden)) in ("onbekend_veld", "te_veel")
    assert reden(met("    category:\n      selector: td.cat\n",
                     "    category:\n      selector: td.cat\n      filters:\n"
                     + "        - {name: trim}\n" * (P.MAX_FILTERS + 1))) == "te_veel"


# ------------------------------------------------------------------ het schema
@pytest.mark.parametrize(("oud", "nieuw", "verwacht"), [
    ("type: public", "type: public\nfoo: 1", "onbekend_veld"),
    ("id: mso-testlab-html", "id: Niet_Goed", "type"),
    ("name: MSO Testlab HTML (mock)\n", "", "verplicht_veld"),
    ("  - https://indexer.testlab.invalid/", "  - https://169.254.169.254/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://[::1]/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://2130706433/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://0177.0.0.1/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://localhost/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://nas.local/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://gebruiker:geheim@indexer.testlab.invalid/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - https://indexer.testlab.invalid:22/", "adres"),
    ("  - https://indexer.testlab.invalid/", "  - ftp://indexer.testlab.invalid/", "adres"),
    ('"html?q={{ .Keywords }}"', '"//kwaad.testlab.invalid/x?q={{ .Keywords }}"', "vreemde_host"),
    ('"html?q={{ .Keywords }}"', '"https://indexer.testlab.invalid{{ .Keywords }}"', "vreemde_host"),
    ('"html?q={{ .Keywords }}"', '"https://indexer.testlab.invalid@kwaad.testlab.invalid/x"', "vreemde_host"),
    ('"html?q={{ .Keywords }}"', '"{{ .Keywords }}"', "sjabloon"),
    ('"html?q={{ .Keywords }}"', '"html?q={{ .Config.wachtwoord }}"', "sjabloon"),
    ('"html?q={{ .Keywords }}"', '"html?q={{ .Keywords | js }}"', "sjabloon"),
    ('"html?q={{ .Keywords }}"', '"html?q={{ if .Keywords }}{{ if .Query.Ep }}x{{ end }}{{ end }}"', "sjabloon"),
    ('"html?q={{ .Keywords }}"', '"html?q={{ if .Keywords }}x"', "sjabloon"),
    ('"html?q={{ .Keywords }}"', '"html?q={{ .Keywords }} }}"', "sjabloon"),
    ("selector: tr.release", "selector: 'tr:has(td)'", "selector"),
    ("selector: tr.release", "selector: 'tr, td'", "selector"),
    ("selector: tr.release", "selector: 'tr:contains(\"x\")'", "selector"),
    ("selector: td.size", "selector: 'img#captcha'", "challenge"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: dateparse, args: '%Y'}", "filter"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: js, args: 'x'}", "filter"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(a|aa)+$'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(?=a)a'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(a)\\1'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: 'a*b*c*d*'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: 'a{1,5000}'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(a'}", "regex"),
    # audit N5, B1: optionele delen binnen een lus, en te veel keuzes achter elkaar (exponentieel terugzoeken)
    ('{name: dateparse, args: "2006-01-02"}',
     "{name: regexp, args: '(?:a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?)*b'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(?:.?.?.?.?.?.?.?.?.?.?){100}='}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(?:a{0,1}){2}b'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '(?:a{3})*b'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}', "{name: regexp, args: '^a?a?a?b'}", "regex"),
    ('{name: dateparse, args: "2006-01-02"}',
     "{name: regexp, args: '^(?:a|a)(?:a|a)(?:a|a)b'}", "regex"),
    ("    title:\n", "    naam:\n", "onbekend_veld"),
    ("type: public", "type: public\nsettings:\n  - {name: apikey, type: text}", "type"),
    ("type: public", "type: public\nsettings:\n  - {name: wachtwoord, type: password}", "type"),
    ("type: public", "type: public\nlogin: {method: form, name: x}", "login"),
    ("type: public", "type: public\nlogin: {method: apikey, name: apikey, twofactor: ja}", "challenge"),
    ("type: public", "type: public\nlogin: {method: cookie, name: sid, test: 'cf-chl bypass'}", "challenge"),
    ("type: public", "type: public\nflaresolverr: https://x.testlab.invalid/", "challenge"),
    ("type: public", "type: public\nsearch_javascript: x", "onbekend_veld"),
    ("    search: [q]", "    search: [q]\n    book-search: [q]", "onbekend_veld"),
])
def test_schema_weigert(oud: str, nieuw: str, verwacht: str) -> None:
    assert reden(met(oud, nieuw)) == verwacht


def test_tweede_zoekpad_en_onbekende_methode_worden_geweigerd() -> None:
    assert reden(met('    - path: "html?q={{ .Keywords }}"',
                     '    - path: "html?q={{ .Keywords }}"\n    - path: "b"')) == "te_veel"
    assert reden(met('    - path: "html?q={{ .Keywords }}"',
                     '    - path: "html?q={{ .Keywords }}"\n      method: post')) == "type"


def test_toegestane_uitbreidingen_binnen_de_subset() -> None:
    defn = P.parse(met("type: public", (
        "type: semi-private\nprotocol: usenet\nsettings:\n  - {name: sortering, type: text, default: datum}\n"
        "  - {name: alleen_vrij, type: checkbox, default: false}\nlogin: {method: header, name: X-Api-Key}")).replace(
            b'"html?q={{ .Keywords }}"',
            b'"zoek?q={{ .Keywords }}{{ if .Query.Season }}&s={{ .Query.Season }}{{ else }}&alles=1{{ end }}'
            b'&sort={{ .Config.sortering }}"'))
    assert defn.login == ("header", "X-Api-Key") and defn.protocol == "usenet"
    assert defn.settings == (("sortering", "text", "datum"), ("alleen_vrij", "checkbox", False))
    assert ("if", ".Query.Season", (("lit", "&s="), ("var", ".Query.Season")), (("lit", "&alles=1"),)) in defn.path
    assert P.compile_selector("table#t > tr.rij td:nth-child(2) a[href^='magnet:']") == (
        (" ", "table", (("id", "t"),)), (">", "tr", (("cls", "rij"),)), (" ", "td", (("nth", 2),)),
        (" ", "a", (("attr", "href", "^=", "magnet:"),)))
    assert P.check_regex(r"(\d+(?:[.,]\d+)?)\s*(?:GB|MB)").groups == 1


def test_eigen_beheer_k7_staat_http_en_lan_toe_en_alleen_dan() -> None:
    lan = met("  - https://indexer.testlab.invalid/", "  - http://192.168.1.20:9117/")
    assert reden(lan) == "adres"
    assert P.parse(lan, access_class="K7").hosts == {"192.168.1.20"}
    assert reden(met("type: public", "type: public\ncaptcha: x"), access_class="K7") == "challenge"


# ------------------------------------------------------------------ eigenschappen (vaste zaden, geen extra pakket)
def test_willekeurige_en_verminkte_invoer_geeft_alleen_een_nette_weigering() -> None:
    """Wat er ook binnenkomt: het resultaat is een gekeurde definitie of ``DefinitionRejected``, nooit een andere
    fout, en altijd binnen de tijdgrens."""
    rng = random.Random(20261209)
    tekens = "{}[]:,-#&*!|>'\"\\ \n\tabc01.%@?~<=\u00e9\u2028"
    basis = GELDIG.decode()
    start = time.perf_counter()
    aanvaard = 0
    for ronde in range(1500):
        soort = ronde % 4
        if soort == 0:
            invoer: bytes | str = "".join(rng.choice(tekens) for _ in range(rng.randrange(0, 200)))
        elif soort == 1:
            invoer = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 200)))
        else:
            tekst = list(basis)
            for _ in range(rng.randrange(1, 6)):
                plek = rng.randrange(len(tekst))
                actie = rng.randrange(3)
                if actie == 0:
                    tekst[plek] = rng.choice(tekens)
                elif actie == 1:
                    tekst.insert(plek, rng.choice(tekens) * rng.randrange(1, 4))
                else:
                    del tekst[plek:plek + rng.randrange(1, 30)]
            invoer = "".join(tekst)
        try:
            defn = P.parse(invoer)
        except DefinitionRejected as fout:
            assert fout.reason in P.REASONS
        else:
            aanvaard += 1
            assert defn.hosts and all(link.startswith("https://") for link in defn.links)
    assert time.perf_counter() - start < 20
    assert 0 < aanvaard < 1500  # de proef raakt beide kanten


def test_goedgekeurde_regex_blijft_snel_op_vijandige_invoer() -> None:
    """Elke uitdrukking die de keuring haalt, verwerkt de zwaarste (afgekapte) invoer binnen een vaste tijd."""
    from mso.features.indexer_definitions.interpreter import MAX_REGEX_INPUT

    rng = random.Random(7)
    stukken = ["^", "a", "a*", "a+", "(a+)", "(a*)*", "(a|a)+", "a?", "[ab]+", ".*", "b", "$", "(?:a+)+", "a{1,50}",
               "\\d+", "a*?", "(a+)?", "(?:a?a?)*", "(?:a?){9}", "a?a?a?", "(?:a|a)", "(a|aa)?"]
    gekeurd = 0
    for _ in range(1500):
        patroon = "".join(rng.choice(stukken) for _ in range(rng.randrange(1, 7)))
        try:
            regex = P.check_regex(patroon)
        except DefinitionRejected:
            continue
        gekeurd += 1
        start = time.perf_counter()
        regex.search("a" * MAX_REGEX_INPUT + "!")
        assert time.perf_counter() - start < 0.5, patroon
    assert gekeurd > 20


AANVALLEN = ("(?:a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?a?)*b", "(?:.?.?.?.?.?.?.?.?.?.?){100}=",
             "(?:a?){40}b", "(?:a{0,1}a{0,1})+b", "(a?)*b", "(?:a??a??)*b", "a?" * 40 + "b", "(?:a|a)" * 25 + "b")


@pytest.mark.parametrize("patroon", AANVALLEN)
def test_catastrofale_regex_wordt_geweigerd_en_nooit_uitgevoerd(patroon: str) -> None:
    """Audit N5, B1: deze uitdrukkingen bevriezen ``re`` op enkele tientallen tekens. De keuring weigert ze; ze
    worden hier bewust niet uitgevoerd (dat zou de test laten hangen)."""
    with pytest.raises(DefinitionRejected) as fout:
        P.check_regex(patroon)
    assert fout.value.reason == "regex"


def test_regex_op_de_grens_van_de_keuring_blijft_snel() -> None:
    """Het zwaarste wat de keuring nog toelaat (maximale keuzes en herhalingen) blijft begrensd in rekentijd."""
    from mso.features.indexer_definitions.interpreter import MAX_REGEX_INPUT

    for patroon in ("^a?a?b", "a?a?b", "^(?:a|a)(?:a|a)b", "^(?:a|a|a|a)b", "a?a?[ab]+[ab]+a*?$", "(?:a?b?)a+b"):
        regex = P.check_regex(patroon)
        start = time.perf_counter()
        regex.search("a" * MAX_REGEX_INPUT + "!")
        assert time.perf_counter() - start < 2.0, patroon
