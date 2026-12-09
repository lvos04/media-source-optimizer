"""Lader en schema van de veilige Cardigann-subset (architectuur §4.3, dreigingsmodel §4.5 en §4.6).

Een definitie is onvertrouwde data. Dit bestand voert niets uit: het leest een strikte YAML-deelverzameling met
een eigen lezer (geen objecttags, geen ankers of aliassen, begrensd in grootte, diepte en knopen), toetst het
resultaat aan een gesloten schema (onbekend veld = weigering) en zet sjablonen, selectoren en reguliere
uitdrukkingen om naar vaste gegevens. Elke weigering is een ``DefinitionRejected`` met een vaste reden."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import re._constants as _sre_c
import re._parser as _sre  # ontleedboom van de standaardbibliotheek: uitdrukkingen keuren, niet uitvoeren
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from mso.features.indexer_engine.contract import _SECRET_WORDS, OTHER_CATEGORY
from mso.features.indexer_engine.fetch import CATALOG_PORTS
from mso.features.newznab_server.xmlout import CAT_NAMES

SCHEMA_VERSION = 1
MAX_BYTES = 64 * 1024
MAX_DEPTH = 12
MAX_NODES = 2000
MAX_LINKS = 8
MAX_CATEGORIES = 200
MAX_SETTINGS = 20
MAX_INPUTS = 20
MAX_FIELDS = 40
MAX_FILTERS = 8            # per veld
MAX_TEMPLATE = 500         # tekens per sjabloon
MAX_ACTIONS = 20           # plaatshouders per sjabloon
MAX_SELECTOR = 200         # tekens per selector
MAX_COMPOUNDS = 8          # delen per selector
MAX_REGEX_LEN = 200
MAX_REGEX_LOOPS = 4        # herhalingen per uitdrukking (zonder ^ vooraan telt het zoeken zelf als één herhaling);
#                            met interpreter.MAX_REGEX_INPUT begrenst dit de rekentijd van één filterstap
MAX_REGEX_REPEAT = 100     # hoogste telwaarde in {n,m}
MAX_REGEX_WAYS = 4         # product van de keuzes buiten een herhaling (? telt 2, a|b het aantal takken)
BUDGETS = {k: v for k, v in dict(globals()).items() if k.startswith("MAX_")}

REASONS = ("te_groot", "ongeldige_yaml", "alias", "objecttag", "te_diep", "te_veel_knopen", "geen_mapping",
           "onbekend_veld", "verplicht_veld", "type", "adres", "vreemde_host", "sjabloon", "regex", "filter",
           "selector", "te_veel", "script", "challenge", "login")
FIELD_NAMES = ("title", "details", "download", "magnet", "infohash", "size", "seeders", "leechers", "grabs",
               "date", "category", "files", "imdbid", "tvdbid", "tmdbid")
QUERY_VARS = (".Keywords", ".Query.Q", ".Query.Season", ".Query.Ep", ".Query.IMDBID", ".Query.IMDBIDShort",
              ".Query.TVDBID", ".Query.TMDBID", ".Query.Limit", ".Query.Offset", ".Categories")
MODES = {"search": "search", "tv-search": "tvsearch", "movie-search": "movie"}
MODE_PARAMS = ("q", "season", "ep", "imdbid", "tvdbid", "tmdbid")
LOGIN_METHODS = ("apikey", "header", "cookie")
# Go-indelingen zoals Cardigann ze schrijft → vaste Python-indeling ("iso", "rfc" en "unix" hebben een eigen lezer).
DATE_LAYOUTS = {
    "2006-01-02": "%Y-%m-%d", "2006-01-02 15:04": "%Y-%m-%d %H:%M", "2006-01-02 15:04:05": "%Y-%m-%d %H:%M:%S",
    "02-01-2006": "%d-%m-%Y", "02/01/2006": "%d/%m/%Y", "01/02/2006": "%m/%d/%Y", "02 Jan 2006": "%d %b %Y",
    "Jan 02 2006": "%b %d %Y", "2006-01-02T15:04:05Z07:00": "iso", "Mon, 02 Jan 2006 15:04:05 -0700": "rfc",
    "unix": "unix",
}
_SCRIPT_KEYS = frozenset({"script", "scripts", "javascript", "js", "eval", "exec", "code", "lua", "python",
                          "shell", "command"})
_CHALLENGE_MARKS = ("captcha", "challenge", "solver", "flaresolverr", "cloudflare", "turnstile", "cf_chl",
                    "cf-chl", "twofactor", "2fa", "totp")
_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa", ".intranet")
_CAT_IDS = {name.lower(): cid for cid, name in CAT_NAMES.items()}
_KEYNAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ ./-]*")
_INT = re.compile(r"-?\d{1,18}")
_ESC = {'"': '"', "\\": "\\", "/": "/", "n": "\n", "t": "\t", "r": "\r"}
_ACTION = re.compile(r"(\{\{.*?\}\})")
_VAR = re.compile(r"\.[A-Za-z][A-Za-z0-9_.]*")
_PATH = re.compile(r"[A-Za-z0-9_:@-]+(\.[A-Za-z0-9_:@-]+)*")
_SIMPLE = re.compile(r"""
    (?P<tag>[A-Za-z][A-Za-z0-9]*|\*)
  | \.(?P<cls>[A-Za-z0-9_-]+)
  | \#(?P<id>[A-Za-z0-9_-]+)
  | \[(?P<attr>[A-Za-z_][A-Za-z0-9_:-]*)(?:(?P<op>[~^$*]?=)(?P<q>["']?)(?P<val>[^"'\]]*)(?P=q))?\]
  | :nth-child\((?P<nth>\d{1,4})\)
  | :(?P<pseudo>first-child|last-child)
""", re.X)


class DefinitionRejected(ValueError):
    """Weigering met een vaste reden uit ``REASONS``. De tekst is voor de beheerder en bevat hooguit een korte,
    afgekapte naam uit de definitie (weergeven als tekst)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _no(reason: str, message: str) -> DefinitionRejected:
    return DefinitionRejected(reason, message)


# ------------------------------------------------------------------ strikte YAML-deelverzameling
class _Reader:
    """Leest blok- en stroomvormen, tekst met en zonder aanhalingstekens en blokteksten (``|``, ``>``).
    Niet ondersteund en dus geweigerd: ankers, aliassen, tags, samengestelde sleutels, meerdere documenten,
    tekst of stroomvormen over meerdere regels."""

    def __init__(self, text: str) -> None:
        self.lines = text.split("\n")
        self.i = 0
        self.nodes = 0

    def fail(self, reason: str, message: str) -> DefinitionRejected:
        return _no(reason, f"{message} (regel {self.i + 1})")

    def count(self) -> None:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise self.fail("te_veel_knopen", f"Meer dan {MAX_NODES} knopen")

    def peek(self) -> tuple[int, str] | None:
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            body = raw.lstrip(" ")
            if not body.strip() or body.startswith("#"):
                self.i += 1
                continue
            if body[0] == "\t":
                raise self.fail("ongeldige_yaml", "Tab in de inspringing")
            return len(raw) - len(body), body.rstrip()
        return None

    @staticmethod
    def key(text: str) -> tuple[str, str] | None:
        pos = text.find(": ")
        if pos < 0:
            if not text.endswith(":"):
                return None
            pos = len(text) - 1
        name = text[:pos].rstrip()
        return (name, text[pos + 1:].strip()) if _KEYNAME.fullmatch(name) else None

    @staticmethod
    def is_item(text: str) -> bool:
        return text == "-" or text.startswith("- ")

    def block(self, indent: int, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise self.fail("te_diep", f"Dieper genest dan {MAX_DEPTH} lagen")
        text = self.lines[self.i].strip()
        if self.is_item(text):
            return self.seq(indent, depth)
        if self.key(text) is not None:
            return self.map(indent, depth)
        self.i += 1
        return self.scalar(text, depth)

    def map(self, indent: int, depth: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        while (nxt := self.peek()) and nxt[0] == indent and not self.is_item(nxt[1]):
            pair = self.key(nxt[1])
            if pair is None:
                raise self.fail("ongeldige_yaml", "Sleutel verwacht")
            if pair[0] in out:
                raise self.fail("ongeldige_yaml", "Dubbele sleutel")
            self.i += 1
            self.count()
            out[pair[0]] = self.value(pair[1], indent, depth)
        if nxt and nxt[0] > indent:
            raise self.fail("ongeldige_yaml", "Onverwachte inspringing")
        return out

    def value(self, rest: str, indent: int, depth: int) -> Any:
        if not rest or rest.startswith("#"):
            nxt = self.peek()
            if nxt and (nxt[0] > indent or (nxt[0] == indent and self.is_item(nxt[1]))):
                return self.block(nxt[0], depth + 1)
            return None
        if rest[0] in "|>":
            return self.block_scalar(rest, indent)
        return self.scalar(rest, depth + 1)

    def seq(self, indent: int, depth: int) -> list[Any]:
        out: list[Any] = []
        while (nxt := self.peek()) and nxt[0] == indent and self.is_item(nxt[1]):
            self.count()
            rest = nxt[1][1:].lstrip(" ")
            if not rest or rest.startswith("#"):
                self.i += 1
                inner = self.peek()
                out.append(self.block(inner[0], depth + 1) if inner and inner[0] > indent else None)
            elif rest[0] in "|>":
                self.i += 1
                out.append(self.block_scalar(rest, indent))
            elif self.is_item(rest) or self.key(rest) is not None:
                col = indent + len(nxt[1]) - len(rest)
                self.lines[self.i] = " " * col + rest  # het item loopt door als blok op zijn eigen kolom
                out.append(self.block(col, depth + 1))
            else:
                self.i += 1
                out.append(self.scalar(rest, depth + 1))
        if nxt and nxt[0] > indent:
            raise self.fail("ongeldige_yaml", "Onverwachte inspringing")
        return out

    def block_scalar(self, header: str, indent: int) -> str:
        match = re.fullmatch(r"([|>])([+-]?)(?:\s+#.*)?", header)
        if match is None:
            raise self.fail("ongeldige_yaml", "Onbekende kop van een bloktekst")
        lines: list[str] = []
        base: int | None = None
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            if raw.strip():
                col = len(raw) - len(raw.lstrip(" "))
                if col <= indent:
                    break
                base = col if base is None else base
                if col < base:
                    raise self.fail("ongeldige_yaml", "Onverwachte inspringing in een bloktekst")
                lines.append(raw[base:])
            else:
                lines.append("")
            self.i += 1
        while lines and not lines[-1]:
            lines.pop()
        self.count()
        text = ("\n" if match[1] == "|" else " ").join(lines)
        return text + ("" if match[2] == "-" or not text else "\n")

    def scalar(self, text: str, depth: int) -> Any:
        first = text[0]
        if first in "&*":
            raise self.fail("alias", "Ankers en aliassen zijn niet toegestaan")
        if first == "!":
            raise self.fail("objecttag", "Tags zijn niet toegestaan")
        if first in "[{":
            value, pos = self.flow(text, 0, depth)
        elif first in "\"'":
            value, pos = self.quoted(text, 0)
            self.count()
        elif first in "|>%@`?,]}" or text[:2] in ("- ", ": ") or text in ("-", ":", "---", "..."):
            raise self.fail("ongeldige_yaml", "Onverwacht teken")
        else:
            cut = text.find(" #")
            plain = text if cut < 0 else text[:cut].rstrip()
            if ": " in plain or plain.endswith(":"):
                raise self.fail("ongeldige_yaml", "Dubbele punt in tekst zonder aanhalingstekens")
            self.count()
            return _typed(plain)
        tail = text[pos:].strip()
        if tail and not tail.startswith("#"):
            raise self.fail("ongeldige_yaml", "Onverwachte tekst na een waarde")
        return value

    def quoted(self, s: str, pos: int) -> tuple[str, int]:
        quote, out, i = s[pos], [], pos + 1
        while i < len(s):
            ch = s[i]
            if ch == quote:
                if quote == "'" and s[i + 1:i + 2] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), i + 1
            if ch == "\\" and quote == '"':
                esc = s[i + 1:i + 2]
                if esc not in _ESC:
                    raise self.fail("ongeldige_yaml", "Onbekende escape; gebruik enkele aanhalingstekens")
                out.append(_ESC[esc])
                i += 2
                continue
            out.append(ch)
            i += 1
        raise self.fail("ongeldige_yaml", "Tekst niet afgesloten")

    def flow(self, s: str, pos: int, depth: int) -> tuple[Any, int]:
        if depth > MAX_DEPTH:
            raise self.fail("te_diep", f"Dieper genest dan {MAX_DEPTH} lagen")
        self.count()
        close = "]" if s[pos] == "[" else "}"
        out: Any = [] if close == "]" else {}
        i = _ws(s, pos + 1)
        if s[i:i + 1] == close:
            return out, i + 1
        while True:
            if close == "}":
                name, i = self.flow_item(s, i, depth, key=True)
                i = _ws(s, i)
                if s[i:i + 1] != ":" or name in out:
                    raise self.fail("ongeldige_yaml", "Sleutel met dubbele punt verwacht, of dubbele sleutel")
                out[name], i = self.flow_item(s, _ws(s, i + 1), depth, key=False)
            else:
                item, i = self.flow_item(s, i, depth, key=False)
                out.append(item)
            i = _ws(s, i)
            if s[i:i + 1] == close:
                return out, i + 1
            if s[i:i + 1] != ",":
                raise self.fail("ongeldige_yaml", "Lijst of afbeelding niet afgesloten op dezelfde regel")
            i = _ws(s, i + 1)

    def flow_item(self, s: str, i: int, depth: int, *, key: bool) -> tuple[Any, int]:
        ch = s[i:i + 1]
        if ch in ("&", "*"):
            raise self.fail("alias", "Ankers en aliassen zijn niet toegestaan")
        if ch == "!":
            raise self.fail("objecttag", "Tags zijn niet toegestaan")
        if ch in ("[", "{") and not key:
            return self.flow(s, i, depth + 1)
        if ch in ('"', "'"):
            self.count()
            return self.quoted(s, i)
        j = i
        while j < len(s) and s[j] not in (",[]{}:" if key else ",[]{}"):
            j += 1
        plain = s[i:j].strip()
        if not plain:
            raise self.fail("ongeldige_yaml", "Waarde verwacht")
        self.count()
        return (plain if key else _typed(plain)), j


def _ws(s: str, i: int) -> int:
    while i < len(s) and s[i] == " ":
        i += 1
    return i


def _typed(plain: str) -> Any:
    if plain in ("~", "null", "Null", "NULL"):
        return None
    if plain in ("true", "True", "TRUE"):
        return True
    if plain in ("false", "False", "FALSE"):
        return False
    return int(plain) if _INT.fullmatch(plain) else plain


def load_yaml(data: bytes | str) -> Any:
    """Lees één document uit de strikte deelverzameling. Geen uitvoering, geen objecten: alleen ``dict``, ``list``,
    ``str``, ``int``, ``bool`` en ``None``."""
    raw = data.encode("utf-8", "surrogatepass") if isinstance(data, str) else bytes(data)
    if len(raw) > MAX_BYTES:
        raise _no("te_groot", f"Definitie is groter dan {MAX_BYTES // 1024} KiB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _no("ongeldige_yaml", "Geen geldige UTF-8") from None
    text = text.removeprefix("﻿").replace("\r\n", "\n")
    if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in text):
        raise _no("ongeldige_yaml", "Stuurteken in de definitie")
    reader = _Reader(text)
    first = reader.peek()
    if first == (0, "---"):
        reader.i += 1
        first = reader.peek()
    if first is None:
        return None
    value = reader.block(first[0], 0)
    if reader.peek() is not None:
        raise reader.fail("ongeldige_yaml", "Onverwachte inhoud na het document")
    return value


# ------------------------------------------------------------------ reguliere uitdrukkingen: keuren, niet vertrouwen
def check_regex(pattern: str) -> re.Pattern[str]:
    """Alleen uitdrukkingen zonder terugverwijzing, vooruit- of terugblik, kwantor binnen een herhaling of keuze
    binnen een herhaling, met hooguit ``MAX_REGEX_LOOPS`` herhalingen (zoeken zonder ``^`` telt mee) en hooguit
    ``MAX_REGEX_WAYS`` combinaties van keuzes (elke ``?`` verdubbelt, elke ``a|b`` vermenigvuldigt met het aantal
    takken). Zo is de rekentijd een veelterm van lage graad in de (afgekapte) invoer en kan één filterstap de
    tijdgrens van de interpreter niet ver overschrijden. Python kent geen tijdgrens binnen één uitdrukking; daarom
    deze keuring vooraf."""
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_REGEX_LEN:
        raise _no("regex", f"Reguliere uitdrukking ontbreekt of is langer dan {MAX_REGEX_LEN} tekens")
    try:
        tree = _sre.parse(pattern)
        anchored = len(tree) > 0 and tree[0][0] is _sre_c.AT and tree[0][1] in (
            _sre_c.AT_BEGINNING, _sre_c.AT_BEGINNING_STRING)
        ways = [1]
        loops = _regex_walk(tree, False, ways) + (0 if anchored else 1)
        if loops > MAX_REGEX_LOOPS:
            raise _no("regex", f"Meer dan {MAX_REGEX_LOOPS} herhalingen in een reguliere uitdrukking")
        return re.compile(pattern)
    except (re.error, RecursionError, OverflowError, ValueError) as exc:
        if isinstance(exc, DefinitionRejected):
            raise
        raise _no("regex", "Reguliere uitdrukking is ongeldig") from None


def _regex_choice(ways: list[int], factor: int) -> None:
    ways[0] *= factor
    if ways[0] > MAX_REGEX_WAYS:
        raise _no("regex", "Te veel optionele delen of keuzes in een reguliere uitdrukking")


def _regex_walk(items: Any, looped: bool, ways: list[int]) -> int:
    """Telt de herhalingen. Binnen een herhaling is élke kwantor verboden, ook ``?`` en ``{0,1}``: een rij
    optionele delen in een lus zoekt exponentieel terug. Buiten een lus telt een optioneel deel als keuze."""
    loops = 0
    for op, arg in items:
        if op in (_sre_c.GROUPREF, _sre_c.GROUPREF_EXISTS, _sre_c.ASSERT, _sre_c.ASSERT_NOT):
            raise _no("regex", "Terugverwijzing of vooruit-/terugblik is niet toegestaan")
        if op in (_sre_c.MAX_REPEAT, _sre_c.MIN_REPEAT, _sre_c.POSSESSIVE_REPEAT):
            low, high, sub = arg
            if looped:
                raise _no("regex", "Geneste herhaling is niet toegestaan")
            if high != _sre_c.MAXREPEAT and high > MAX_REGEX_REPEAT:
                raise _no("regex", f"Herhaling boven {MAX_REGEX_REPEAT} is niet toegestaan")
            if high == _sre_c.MAXREPEAT or high > 1:
                loops += 1 + _regex_walk(sub, True, ways)
            else:
                if low != high:
                    _regex_choice(ways, 2)
                loops += _regex_walk(sub, looped, ways)
        elif op is _sre_c.SUBPATTERN:
            loops += _regex_walk(arg[3], looped, ways)
        elif op is _sre_c.ATOMIC_GROUP:
            loops += _regex_walk(arg, looped, ways)
        elif op is _sre_c.BRANCH:
            if looped:
                raise _no("regex", "Keuze binnen een herhaling is niet toegestaan")
            _regex_choice(ways, len(arg[1]))
            loops += sum(_regex_walk(branch, looped, ways) for branch in arg[1])
    return loops


# ------------------------------------------------------------------ sjablonen: vervanging uit een vaste lijst
def compile_template(text: Any, config_vars: frozenset[str] = frozenset()) -> tuple[Any, ...]:
    """Zet een sjabloon om naar vaste delen: ``("lit", tekst)``, ``("var", naam)`` of ``("if", naam, dan, anders)``.
    Alleen plaatshouders uit de vaste lijst en ``if``/``else``/``end`` op aanwezigheid, niet genest. Er is geen
    sjabloonmotor: ``interpreter.render`` vult deze delen in door vervanging."""
    if not isinstance(text, str) or len(text) > MAX_TEMPLATE:
        raise _no("sjabloon", f"Sjabloon ontbreekt of is langer dan {MAX_TEMPLATE} tekens")
    allowed = set(QUERY_VARS) | {f".Config.{name}" for name in config_vars}
    parts = _ACTION.split(text)
    if len(parts) // 2 > MAX_ACTIONS:
        raise _no("sjabloon", f"Meer dan {MAX_ACTIONS} plaatshouders in een sjabloon")
    out: list[Any] = []
    target, branch = out, None  # branch = [naam, dan, anders, in_else]
    for index, part in enumerate(parts):
        if index % 2 == 0:
            if "{{" in part or "}}" in part:
                raise _no("sjabloon", "Losse accolades in een sjabloon")
            if part:
                target.append(("lit", part))
            continue
        words = part[2:-2].split()
        if len(words) == 1 and _VAR.fullmatch(words[0]) and words[0] in allowed:
            target.append(("var", words[0]))
        elif len(words) == 2 and words[0] == "if" and words[1] in allowed and branch is None:
            branch = [words[1], [], [], False]
            target = branch[1]
        elif words == ["else"] and branch is not None and not branch[3]:
            branch[3], target = True, branch[2]
        elif words == ["end"] and branch is not None:
            out.append(("if", branch[0], tuple(branch[1]), tuple(branch[2])))
            target, branch = out, None
        else:
            raise _no("sjabloon", f"Sjabloon buiten de vaste lijst: {part[:40]}")
    if branch is not None:
        raise _no("sjabloon", "Sjabloon met een niet-afgesloten voorwaarde")
    return tuple(out)


# ------------------------------------------------------------------ selectoren
def compile_selector(text: Any) -> tuple[tuple[str, str, tuple[tuple[Any, ...], ...]], ...]:
    """CSS-deelverzameling: tag, ``.klasse``, ``#id``, ``[attr]``, ``[attr=waarde]`` (ook ``^= $= *= ~=``),
    ``:nth-child(n)``, ``:first-child``, ``:last-child``; combinators spatie en ``>``. Geeft per deel
    ``(combinator, tag, toetsen)``. Al het andere (``:has``, ``:contains``, komma-lijsten) is een weigering."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_SELECTOR:
        raise _no("selector", f"Selector ontbreekt of is langer dan {MAX_SELECTOR} tekens")
    text, pos, comb = text.strip(), 0, " "
    out: list[tuple[str, str, tuple[tuple[Any, ...], ...]]] = []
    while pos < len(text):
        tag, tests = "", []
        start = pos
        while (m := _SIMPLE.match(text, pos)) is not None:
            if m["tag"] is not None:
                if pos != start:
                    break
                tag = m["tag"].lower()
            elif m["cls"] is not None:
                tests.append(("cls", m["cls"]))
            elif m["id"] is not None:
                tests.append(("id", m["id"]))
            elif m["attr"] is not None:
                tests.append(("attr", m["attr"].lower(), m["op"], m["val"] or ""))
            elif m["nth"] is not None:
                tests.append(("nth", int(m["nth"])))
            else:
                tests.append((m["pseudo"].split("-")[0],))
            pos = m.end()
        if pos == start:
            raise _no("selector", f"Selector buiten de toegestane deelverzameling: {text[:40]}")
        out.append((comb, tag, tuple(tests)))
        if len(out) > MAX_COMPOUNDS:
            raise _no("selector", f"Selector met meer dan {MAX_COMPOUNDS} delen")
        gap = _ws(text, pos)
        if gap == len(text):
            break
        if text[gap] == ">":
            comb, gap = ">", _ws(text, gap + 1)
        elif gap > pos:
            comb = " "
        if gap == pos or gap == len(text):
            raise _no("selector", f"Selector buiten de toegestane deelverzameling: {text[:40]}")
        pos = gap
    return tuple(out)


def compile_path(text: Any) -> tuple[str, ...]:
    """Pad voor JSON en XML: sleutels of indexen, gescheiden door punten. Geen jokers, geen uitdrukkingen."""
    if not isinstance(text, str) or len(text) > MAX_SELECTOR or not _PATH.fullmatch(text):
        raise _no("selector", "Pad buiten de toegestane vorm (sleutels en indexen met punten)")
    return tuple(text.split("."))


# ------------------------------------------------------------------ het schema
@dataclass(frozen=True)
class FieldSpec:
    name: str
    selector: tuple[Any, ...]
    attribute: str | None = None
    optional: bool = False
    filters: tuple[tuple[str, tuple[Any, ...]], ...] = ()


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    protocol: str
    type: str
    language: str
    links: tuple[str, ...]
    hosts: frozenset[str]
    categories: tuple[tuple[str, int], ...]      # eigen categorie → Newznab-nummer
    modes: tuple[tuple[str, tuple[str, ...]], ...]
    settings: tuple[tuple[str, str, Any], ...]   # naam, soort, standaardwaarde (nooit een geheim)
    login: tuple[str, str] | None                # (methode, naam van parameter, kop of cookie)
    path: tuple[Any, ...]
    inputs: tuple[tuple[str, tuple[Any, ...]], ...]
    response: str                                # html | json | xml
    rows: tuple[Any, ...]
    fields: tuple[FieldSpec, ...]
    sha256: str
    doc: dict[str, Any]                          # de gekeurde gegevens, voor vergelijking tussen versies
    version: int = 0
    schema_version: int = SCHEMA_VERSION

    @property
    def label(self) -> str:
        return f"{self.version}:{self.sha256[:12]}"


def _need(ok: Any, reason: str, message: str) -> None:
    if not ok:
        raise _no(reason, message)


def _keys(node: Any, allowed: tuple[str, ...], where: str, required: tuple[str, ...] = ()) -> dict[str, Any]:
    _need(isinstance(node, dict), "type", f"{where} moet uit velden bestaan")
    unknown = sorted(set(node) - set(allowed))
    _need(not unknown, "onbekend_veld", f"Onbekend veld in {where}: {unknown[0][:40] if unknown else ''}")
    missing = [k for k in required if node.get(k) is None]
    _need(not missing, "verplicht_veld", f"Verplicht veld ontbreekt in {where}: {missing[0] if missing else ''}")
    return node


def _text(value: Any, where: str, limit: int = 200, pattern: str | None = None) -> str:
    _need(isinstance(value, str) and 0 < len(value) <= limit, "type", f"{where} moet tekst zijn (hooguit {limit})")
    _need(pattern is None or re.fullmatch(pattern, value), "type", f"{where} heeft een ongeldige vorm")
    return value


def _items(value: Any, where: str, limit: int, minimum: int = 0) -> list[Any]:
    _need(isinstance(value, list) and len(value) >= minimum, "type", f"{where} moet een lijst zijn")
    _need(len(value) <= limit, "te_veel", f"{where}: meer dan {limit}")
    return value


def _scan(node: Any, sensitive: bool = False) -> None:
    """Script en challenge-omzeiling zijn nooit toegestaan (klasse K8), waar in de definitie ze ook staan."""
    if isinstance(node, dict):
        for key, value in node.items():
            low = key.lower()
            _need(low not in _SCRIPT_KEYS, "script", f"Script in een definitie is niet toegestaan: {key[:40]}")
            _need(not any(mark in low for mark in _CHALLENGE_MARKS), "challenge",
                  f"Challenge, CAPTCHA of tweede factor is niet toegestaan (klasse K8): {key[:40]}")
            _scan(value, sensitive or low in ("login", "selector"))
    elif isinstance(node, list):
        for value in node:
            _scan(value, sensitive)
    elif sensitive and isinstance(node, str):
        _need(not any(mark in node.lower() for mark in _CHALLENGE_MARKS), "challenge",
              "Challenge, CAPTCHA of tweede factor is niet toegestaan (klasse K8)")


def check_link(url: Any, *, lan: bool) -> tuple[str, str]:
    """Statische adrescontrole; geeft ``(adres, host)``. De ophaallaag controleert bij elk verzoek opnieuw, ook
    na naamsopvraag. Buiten klasse K7: alleen https, vaste poorten, een publieke naam of een publiek adres."""
    _need(isinstance(url, str) and len(url) <= 300, "adres", "Adres ontbreekt of is te lang")
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise _no("adres", "Adres is ongeldig") from None
    _need(parts.scheme == "https" or (lan and parts.scheme == "http"), "adres", "Alleen https-adressen")
    _need(host and not parts.username and not parts.password and not parts.query and not parts.fragment,
          "adres", "Adres zonder host, of met inloggegevens, zoekdeel of fragment")
    if not lan:
        _need(port is None or (port in CATALOG_PORTS and port != 80), "adres", "Poort niet toegestaan")
        try:
            _need(ipaddress.ip_address(host).is_global, "adres", "Adres is niet publiek")
        except ValueError:
            labels = host.split(".")
            _need(len(labels) > 1 and all(re.fullmatch(r"[a-z0-9-]{1,63}", x) for x in labels)
                  and not labels[-1].isdigit() and not host.endswith(_LOCAL_SUFFIXES), "adres",
                  "Hostnaam is niet publiek of ongeldig")
    return url, host


def _own_host(path: Any, hosts: frozenset[str], where: str) -> None:
    """Een pad is relatief, of een volledig https-adres naar een gedeclareerde host. Het adresdeel staat volledig
    in de vaste tekst: een plaatshouder kan de host niet verlengen of vervangen."""
    _need(isinstance(path, str) and path and "\\" not in path, "sjabloon", f"{where}: pad ontbreekt of is ongeldig")
    head = path.split("{{", 1)[0]
    if not (re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", path) or path.lstrip().startswith("//")):
        _need(head, "sjabloon", f"{where}: een pad begint met vaste tekst")
        return
    try:
        parts = urlsplit(head)
        host = (parts.hostname or "").lower()
    except ValueError:
        host, parts = "", None
    _need(parts is not None and parts.scheme == "https" and host in hosts and not parts.username
          and head[len(f"https://{parts.netloc}"):][:1] in ("/", "?"), "vreemde_host",
          f"{where}: verzoek naar een andere host dan de gedeclareerde adressen")


def _filters(raw: Any, where: str) -> tuple[tuple[str, tuple[Any, ...]], ...]:
    out = []
    for item in _items(raw, f"{where}.filters", MAX_FILTERS):
        item = _keys(item, ("name", "args"), f"{where}.filters", ("name",))
        name, args = item["name"], item.get("args")
        if name in ("trim", "urlencode"):
            _need(args is None, "filter", f"{where}: filter {name} heeft geen argument")
            out.append((name, ()))
        elif name in ("append", "prepend"):
            _need(isinstance(args, str) and len(args) <= 200, "filter", f"{where}: {name} vraagt één tekst")
            out.append((name, (args,)))
        elif name == "replace":
            _need(isinstance(args, list) and len(args) == 2 and all(isinstance(a, str) and len(a) <= 200
                  for a in args) and args[0], "filter", f"{where}: replace vraagt twee teksten")
            out.append((name, tuple(args)))
        elif name == "split":
            _need(isinstance(args, list) and len(args) == 2 and isinstance(args[0], str) and args[0]
                  and type(args[1]) is int and -20 <= args[1] <= 20, "filter",
                  f"{where}: split vraagt een scheidingsteken en een index")
            out.append((name, tuple(args)))
        elif name == "regexp":
            out.append((name, (check_regex(args),)))
        elif name == "dateparse":
            _need(isinstance(args, str) and args in DATE_LAYOUTS, "filter",
                  f"{where}: dateparse kent alleen de vaste indelingen")
            out.append((name, (args,)))
        else:
            raise _no("filter", f"{where}: filter buiten de vaste lijst: {str(name)[:40]}")
    return tuple(out)


def validate(doc: Any, *, access_class: str = "K1", sha256: str = "") -> Definition:
    """Toets gelezen gegevens aan het gesloten schema. ``access_class`` K7 (eigen beheer) staat http en LAN toe."""
    _need(isinstance(doc, dict), "geen_mapping", "Een definitie bestaat uit velden op het hoogste niveau")
    _scan(doc)
    lan = access_class == "K7"
    _keys(doc, ("id", "name", "description", "language", "type", "protocol", "links", "caps", "settings", "login",
                "search"), "de definitie", ("id", "name", "links", "caps", "search"))
    def_id = _text(doc["id"], "id", 40, r"[a-z0-9][a-z0-9-]{0,39}")
    name = _text(doc["name"], "name", 100)
    if doc.get("description") is not None:
        _text(doc["description"], "description", 500)
    language = _text(doc.get("language") or "en-US", "language", 10, r"[a-z]{2}(-[A-Za-z]{2,4})?")
    kind = doc.get("type") or "public"
    _need(kind in ("public", "semi-private", "private"), "type", "type moet public, semi-private of private zijn")
    protocol = doc.get("protocol") or "torrent"
    _need(protocol in ("torrent", "usenet"), "type", "protocol moet torrent of usenet zijn")
    links = tuple(check_link(u, lan=lan) for u in _items(doc["links"], "links", MAX_LINKS, 1))
    hosts = frozenset(host for _, host in links)

    caps = _keys(doc["caps"], ("categorymappings", "modes"), "caps", ("categorymappings", "modes"))
    categories: dict[str, int] = {}
    for item in _items(caps["categorymappings"], "categorymappings", MAX_CATEGORIES):
        item = _keys(item, ("id", "cat", "desc"), "categorymappings", ("id", "cat"))
        _need(type(item["id"]) in (str, int) and len(str(item["id"])) <= 60, "type", "Categorie-id is ongeldig")
        cat = item["cat"]
        _need(type(cat) in (str, int), "type", "Categorie moet een Newznab-naam of -nummer zijn")
        number = cat if type(cat) is int else _CAT_IDS.get(cat.lower(), OTHER_CATEGORY)
        categories[str(item["id"])] = number if 1000 <= number <= 8999 else OTHER_CATEGORY
    modes: dict[str, tuple[str, ...]] = {}
    for mode, params in _keys(caps["modes"], tuple(MODES), "caps.modes").items():
        params = _items(params, f"modes.{mode}", len(MODE_PARAMS))
        _need(all(p in MODE_PARAMS for p in params), "onbekend_veld", f"Onbekende zoekparameter bij {mode}")
        modes[MODES[mode]] = tuple(params)
    _need(modes, "verplicht_veld", "caps.modes noemt geen enkele zoekvorm")

    settings: list[tuple[str, str, Any]] = []
    for item in _items(doc.get("settings") or [], "settings", MAX_SETTINGS):
        item = _keys(item, ("name", "type", "label", "default"), "settings", ("name", "type"))
        sname = _text(item["name"], "settings.name", 30, r"[a-z][a-z0-9_]{0,29}")
        _need(item["type"] in ("text", "checkbox"), "type",
              "settings.type moet text of checkbox zijn; een geheim loopt via login en de kluis")
        _need(not any(word in sname for word in _SECRET_WORDS), "type",
              f"Instelling {sname} lijkt een geheim; een geheim loopt via login en de kluis")
        default = item.get("default")
        _need(default is None or type(default) is (str if item["type"] == "text" else bool), "type",
              f"Standaardwaarde van {sname} past niet bij de soort")
        if item.get("label") is not None:
            _text(item["label"], "settings.label", 100)
        settings.append((sname, item["type"], default))
    _need(len({s[0] for s in settings}) == len(settings), "type", "Dubbele instelling")
    config_vars = frozenset(s[0] for s in settings)

    login = None
    if doc.get("login") is not None:
        raw = doc["login"]
        _need(isinstance(raw, dict), "type", "login moet uit velden bestaan")
        if isinstance(raw.get("path"), str):
            _own_host(raw["path"], hosts, "login")
        # shortcut: geen inlogformulier (vraagt een sessie in de ophaallaag); alleen sleutel, kop of eigen cookie.
        _need(raw.get("method") in LOGIN_METHODS, "login",
              "Inloggen kan alleen met apikey, header of een door de gebruiker aangeleverd cookie")
        _keys(raw, ("method", "name"), "login", ("method", "name"))
        login = (raw["method"], _text(raw["name"], "login.name", 60, r"[A-Za-z0-9_-]+"))

    search = _keys(doc["search"], ("paths", "inputs", "rows", "fields"), "search", ("paths", "rows", "fields"))
    paths = _items(search["paths"], "search.paths", 1, 1)  # één zoekpad: de adapter doet één verzoek per zoekvraag
    first = _keys(paths[0], ("path", "method", "response"), "search.paths", ("path",))
    _need(first.get("method") in (None, "get"), "type", "Alleen de methode get wordt ondersteund")
    _own_host(first["path"], hosts, "search.paths")
    path = compile_template(first["path"], config_vars)
    response = "html"
    if first.get("response") is not None:
        response = _keys(first["response"], ("type",), "response", ("type",))["type"]
        _need(response in ("html", "json", "xml"), "type", "response.type moet html, json of xml zijn")
    inputs = []
    raw_inputs = search.get("inputs") or {}
    _need(isinstance(raw_inputs, dict) and len(raw_inputs) <= MAX_INPUTS, "te_veel", "Te veel of ongeldige inputs")
    for key, value in raw_inputs.items():
        _text(key, "search.inputs", 40, r"[A-Za-z0-9_.\[\]-]+")
        inputs.append((key, compile_template(str(value) if type(value) is int else value, config_vars)))

    pick = compile_selector if response == "html" else compile_path
    rows = pick(_keys(search["rows"], ("selector",), "search.rows", ("selector",))["selector"])
    raw_fields = search["fields"]
    _need(isinstance(raw_fields, dict), "type", "search.fields moet uit velden bestaan")
    _need(len(raw_fields) <= MAX_FIELDS, "te_veel", f"Meer dan {MAX_FIELDS} velden")
    fields = []
    for fname, spec in raw_fields.items():
        _need(fname in FIELD_NAMES, "onbekend_veld", f"Onbekend resultaatveld: {fname[:40]}")
        spec = _keys(spec, ("selector", "attribute", "optional", "filters"), f"fields.{fname}", ("selector",))
        attribute = spec.get("attribute")
        if attribute is not None:
            attribute = _text(attribute, f"fields.{fname}.attribute", 40, r"[A-Za-z_][A-Za-z0-9_:-]*").lower()
        _need(spec.get("optional") in (None, True, False), "type", "optional moet waar of onwaar zijn")
        fields.append(FieldSpec(fname, pick(spec["selector"]), attribute, bool(spec.get("optional")),
                                _filters(spec.get("filters") or [], f"fields.{fname}")))
    names = {f.name for f in fields}
    _need("title" in names and names & {"download", "magnet", "infohash"}, "verplicht_veld",
          "search.fields mist title of een van download, magnet, infohash")
    return Definition(def_id, name, protocol, kind, language, tuple(u for u, _ in links), hosts,
                      tuple(categories.items()), tuple(modes.items()), tuple(settings), login, path, tuple(inputs),
                      response, rows, tuple(fields), sha256, doc)


def parse(data: bytes | str, *, access_class: str = "K1") -> Definition:
    """De enige ingang voor een definitie van buiten: lezen, keuren, omzetten. Faalt nooit anders dan met
    ``DefinitionRejected``."""
    raw = data.encode("utf-8", "surrogatepass") if isinstance(data, str) else bytes(data)
    try:
        return validate(load_yaml(raw), access_class=access_class, sha256=hashlib.sha256(raw).hexdigest())
    except RecursionError:
        raise _no("te_diep", "Definitie is te diep genest") from None
