"""Interpreter van een gekeurde definitie (architectuur §4.3): interpretatie met een budget, geen uitvoering.

Zuiver: geen netwerk, geen database. Een ``Definition`` uit ``parser`` bestaat alleen uit vaste gegevens; dit
bestand vult plaatshouders in door vervanging, leest HTML met de parser van de standaardbibliotheek (zuiver
Python) in een begrensde boom, en past filters uit een vaste lijst toe. Elke overschrijding van stappen, tijd,
invoer, knopen of uitvoer breekt af met ``definition_limit``."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from mso.features.indexer_definitions.parser import DATE_LAYOUTS, Definition, FieldSpec
from mso.features.indexer_engine import fetch as fetchlayer
from mso.features.indexer_engine.contract import SearchQuery
from mso.features.indexer_engine.errors import EngineError

MAX_STEPS = 2_000_000
MAX_SECONDS = 2.0
MAX_INPUT = 2 * 1024 * 1024    # bytes per antwoord; groter is voor een definitie een weigering
MAX_DOM_NODES = 50_000
MAX_DOM_DEPTH = 200
MAX_ATTRS = 32                 # attributen per element
MAX_ROWS = 500                 # resultaten per antwoord; de rest wordt niet gelezen
MAX_FIELD_CHARS = 2000
MAX_REGEX_INPUT = 128          # tekens die een regexp-filter te zien krijgt
BUDGETS = {k: v for k, v in dict(globals()).items() if k.startswith("MAX_")}
_FEED = 64 * 1024
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track",
                   "wbr"})
_CLOSES = {"tr": ("tr", "td", "th"), "td": ("td", "th"), "th": ("td", "th"), "li": ("li",), "option": ("option",)}


class Budget:
    """Stappen en tijd van één interpretatie. ``tick`` wordt bij elke knoop, toets en filterstap aangeroepen."""

    def __init__(self, steps: int = MAX_STEPS, seconds: float = MAX_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.steps, self.clock, self.deadline = steps, clock, clock() + seconds

    def tick(self, n: int = 1) -> None:
        self.steps -= n
        if self.steps < 0 or self.clock() > self.deadline:
            raise EngineError("definition_limit", "Budget van de definitie overschreden (stappen of tijd)")


# ------------------------------------------------------------------ sjablonen invullen en het verzoek bouwen
def render(parts: tuple[Any, ...], values: Mapping[str, str], *, encode: bool) -> str:
    """Vervanging uit de vaste lijst. Met ``encode`` wordt elke ingevulde waarde volledig gecodeerd, zodat een
    zoekterm nooit een pad, host of extra parameter kan vormen."""
    out: list[str] = []
    for part in parts:
        if part[0] == "lit":
            out.append(part[1])
        elif part[0] == "var":
            value = values.get(part[1], "")
            out.append(quote(value, safe="") if encode else value)
        else:
            out.append(render(part[2] if values.get(part[1]) else part[3], values, encode=encode))
    return "".join(out)


def variables(defn: Definition, query: SearchQuery, options: Mapping[str, Any]) -> dict[str, str]:
    def text(value: Any) -> str:
        return "" if value is None else str(value)

    wanted = set(query.categories)
    native = [cid for cid, cat in defn.categories if cat in wanted or cat // 1000 * 1000 in wanted]
    imdb = text(query.imdb_id)
    out = {".Keywords": query.q, ".Query.Q": query.q, ".Query.Season": text(query.season),
           ".Query.Ep": text(query.episode), ".Query.IMDBID": imdb, ".Query.IMDBIDShort": imdb.removeprefix("tt"),
           ".Query.TVDBID": text(query.tvdb_id), ".Query.TMDBID": text(query.tmdb_id),
           ".Query.Limit": text(query.limit), ".Query.Offset": text(query.offset), ".Categories": ",".join(native)}
    for name, kind, default in defn.settings:
        value = options.get(name, default)
        out[f".Config.{name}"] = ("1" if value else "") if kind == "checkbox" else text(value)
    return out


def allowed_hosts(defn: Definition, base_url: str, access_class: str) -> frozenset[str]:
    """De gedeclareerde hosts; alleen bij eigen beheer (K7) telt ook het adres dat de beheerder invoerde."""
    host = (urlsplit(base_url).hostname or "").lower()
    if access_class == "K7" and host:
        return defn.hosts | {host}
    if host not in defn.hosts:
        raise EngineError("blocked_by_policy", "Het adres van de bron hoort niet bij de adressen van de definitie")
    return defn.hosts


def own_url(url: str, base_url: str, hosts: frozenset[str]) -> str | None:
    """Een link uit een definitie of een antwoord: alleen http(s) naar een toegestane host, en nooit van https
    terug naar http. Anders ``None`` (ook voor ``javascript:``, ``data:`` en dergelijke)."""
    try:
        full = urljoin(base_url.rstrip("/") + "/", url.strip())
        parts, base = urlsplit(full), urlsplit(base_url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("https", "http") or (base.scheme == "https" and parts.scheme != "https"):
        return None
    return full if host in hosts and not parts.username and not parts.password else None


def build_request(defn: Definition, base_url: str, query: SearchQuery, options: Mapping[str, Any],
                  access_class: str = "K1") -> tuple[str, dict[str, str], frozenset[str]]:
    """Geeft ``(adres, parameters, toegestane hosts)`` voor één zoekverzoek."""
    hosts = allowed_hosts(defn, base_url, access_class)
    values = variables(defn, query, options)
    url = own_url(render(defn.path, values, encode=True), base_url, hosts)
    if url is None:
        raise EngineError("blocked_by_policy", "Zoekpad wijst buiten de adressen van de definitie")
    params = {key: render(parts, values, encode=False) for key, parts in defn.inputs}
    return url, {k: v for k, v in params.items() if v}, hosts


# ------------------------------------------------------------------ begrensde HTML-boom
class Element:
    __slots__ = ("attrs", "children", "idx", "tag")

    def __init__(self, tag: str, attrs: dict[str, str], idx: int) -> None:
        self.tag, self.attrs, self.idx = tag, attrs, idx
        self.children: list[Element | str] = []


class _Tree(HTMLParser):
    def __init__(self, budget: Budget) -> None:
        super().__init__(convert_charrefs=True)
        self.budget, self.count = budget, 0
        self.root = Element("#root", {}, 0)
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.budget.tick()
        while len(self.stack) > 1 and self.stack[-1].tag in _CLOSES.get(tag, ()):
            self.stack.pop()
        self.count += 1
        if self.count > MAX_DOM_NODES:
            raise EngineError("definition_limit", f"HTML met meer dan {MAX_DOM_NODES} elementen")
        element = Element(tag, {k: v or "" for k, v in attrs[:MAX_ATTRS]}, self.count)
        self.stack[-1].children.append(element)
        if tag not in _VOID:
            if len(self.stack) >= MAX_DOM_DEPTH:
                raise EngineError("parse_error", "HTML te diep genest")
            self.stack.append(element)

    def handle_endtag(self, tag: str) -> None:
        self.budget.tick(len(self.stack))
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if self.stack[-1].tag not in ("script", "style", "template"):  # code is nooit tekst van een resultaat
            self.stack[-1].children.append(data)


def parse_html(body: bytes, budget: Budget) -> Element:
    # shortcut: alleen UTF-8 (onleesbare bytes worden vervangen); een tekensetkeuze per definitie bij echte bronnen.
    text = body.decode("utf-8", "replace")
    tree = _Tree(budget)
    for start in range(0, len(text), _FEED):  # in stukken, zodat de tijdgrens ook tijdens het lezen geldt
        tree.feed(text[start:start + _FEED])
        budget.tick()
    tree.close()
    return tree.root


def _candidates(base: Element, deep: bool, budget: Budget) -> Iterator[tuple[Element, int, int]]:
    todo = [base]
    while todo:
        kids = [c for c in todo.pop().children if not isinstance(c, str)]
        budget.tick(len(kids) + 1)
        for pos, element in enumerate(kids, 1):
            yield element, pos, len(kids)
        if deep:
            todo.extend(kids)


def _matches(el: Element, pos: int, total: int, tag: str, tests: tuple[tuple[Any, ...], ...]) -> bool:
    if tag and tag != "*" and el.tag != tag:
        return False
    for test in tests:
        kind = test[0]
        if kind == "cls":
            ok = test[1] in el.attrs.get("class", "").split()
        elif kind == "id":
            ok = el.attrs.get("id") == test[1]
        elif kind == "attr":
            value, op, want = el.attrs.get(test[1]), test[2], test[3]
            ok = value is not None and (
                op is None or (op == "=" and value == want) or (op == "^=" and value.startswith(want))
                or (op == "$=" and value.endswith(want)) or (op == "*=" and want in value)
                or (op == "~=" and want in value.split()))
        else:
            ok = pos == (test[1] if kind == "nth" else 1 if kind == "first" else total)
        if not ok:
            return False
    return True


def select(roots: list[Element], selector: tuple[Any, ...], budget: Budget) -> list[Element]:
    """Alle elementen die aan de selector voldoen, in documentvolgorde."""
    current = roots
    for comb, tag, tests in selector:
        found: dict[int, Element] = {}
        for base in current:
            for element, pos, total in _candidates(base, comb == " ", budget):
                if element.idx not in found and _matches(element, pos, total, tag, tests):
                    found[element.idx] = element
        current = [found[i] for i in sorted(found)]
    return current


def text_of(el: Element, budget: Budget) -> str:
    parts: list[str] = []
    size = 0
    todo: list[Element | str] = [el]
    while todo and size <= MAX_FIELD_CHARS:
        node = todo.pop()
        budget.tick()
        if isinstance(node, str):
            parts.append(node)
            size += len(node)
        else:
            todo.extend(reversed(node.children))
    return " ".join("".join(parts).split())


# ------------------------------------------------------------------ JSON en XML: alleen paden
def _dig(node: Any, path: tuple[str, ...]) -> Any:
    for segment in path:
        if isinstance(node, dict):
            node = node.get(segment)
        elif isinstance(node, list) and segment.isdigit() and int(segment) < len(node):
            node = node[int(segment)]
        else:
            return None
    return node


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _xml_all(root: Any, path: tuple[str, ...], budget: Budget) -> list[Any]:
    current = [root]
    for depth, segment in enumerate(path):
        if depth == 0 and _local(root.tag) == segment:
            continue  # het pad mag met het wortelelement beginnen
        budget.tick(sum(len(e) for e in current) + 1)
        current = [child for e in current for child in e if _local(child.tag) == segment]
    return current


# ------------------------------------------------------------------ filters uit de vaste lijst
def _date(value: str, layout: str) -> str:
    fmt = DATE_LAYOUTS[layout]
    try:
        if fmt == "unix":
            when = datetime.fromtimestamp(int(value), UTC)
        elif fmt == "rfc":
            when = parsedate_to_datetime(value)
        elif fmt == "iso":
            when = datetime.fromisoformat(value)
        else:
            when = datetime.strptime(value, fmt)
    except (ValueError, TypeError, OverflowError, OSError):
        return ""
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat()


def apply_filters(value: str, filters: tuple[tuple[str, tuple[Any, ...]], ...], budget: Budget) -> str:
    for name, args in filters:
        budget.tick()
        if name == "trim":
            value = value.strip()
        elif name == "replace":
            value = value.replace(args[0], args[1])
        elif name == "append":
            value += args[0]
        elif name == "prepend":
            value = args[0] + value
        elif name == "urlencode":
            value = quote(value, safe="")
        elif name == "split":
            parts = value.split(args[0])
            value = parts[args[1]] if -len(parts) <= args[1] < len(parts) else ""
        elif name == "regexp":
            match = args[0].search(value[:MAX_REGEX_INPUT])
            value = "" if match is None else (match.group(1) if args[0].groups else match.group(0)) or ""
        else:  # dateparse; de lijst is bij het keuren al gesloten
            value = _date(value.strip(), args[0])
        if len(value) > MAX_FIELD_CHARS:
            raise EngineError("definition_limit", "Veld groeit boven de grens voor uitvoer")
    return value


# ------------------------------------------------------------------ uitlezen
def _raw_field(defn: Definition, row: Any, spec: FieldSpec, budget: Budget) -> str | None:
    if defn.response == "html":
        hits = select([row], spec.selector, budget)
        if not hits:
            return None
        return hits[0].attrs.get(spec.attribute) if spec.attribute else text_of(hits[0], budget)
    if defn.response == "json":
        value = _dig(row, spec.selector)
        return None if value is None or isinstance(value, dict | list | bool) else str(value)
    hits = _xml_all(row, spec.selector, budget)
    if not hits:
        return None
    return hits[0].get(spec.attribute) if spec.attribute else " ".join((hits[0].text or "").split())


def extract(defn: Definition, body: bytes, *, budget: Budget | None = None) -> list[dict[str, str]]:
    """Lees de rijen van één antwoord als platte tekstvelden. Een rij zonder titel vervalt. Fouten:
    ``definition_limit`` (budget, invoer), ``parse_error`` (onleesbaar of te diep)."""
    if len(body) > MAX_INPUT:
        raise EngineError("definition_limit", "Antwoord is te groot voor een definitie")
    budget = budget or Budget()
    if defn.response == "html":
        rows: list[Any] = select([parse_html(body, budget)], defn.rows, budget)
    elif defn.response == "json":
        found = _dig(fetchlayer.parse_json(body), defn.rows)
        rows = found if isinstance(found, list) else []
    else:
        rows = _xml_all(fetchlayer.parse_xml(body, max_nodes=MAX_DOM_NODES), defn.rows, budget)
    out: list[dict[str, str]] = []
    for row in rows[:MAX_ROWS]:
        item: dict[str, str] = {}
        for spec in defn.fields:
            budget.tick()
            raw = _raw_field(defn, row, spec, budget)
            if raw is not None:
                value = apply_filters(" ".join(raw[:MAX_FIELD_CHARS].split()), spec.filters, budget)
                if value:
                    item[spec.name] = value
        if item.get("title"):
            out.append(item)
    return out
