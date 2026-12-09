"""Configureerbare HTML-adapter voor toegestane openbare bronnen (A §4.3, "Toegestane HTML-indexers").

- Alleen toegangsklasse K1, K2, K3 of K7; elke andere klasse wordt niet bevraagd.
- Leest met de standaardbibliotheek (``html.parser``): er wordt niets uitgevoerd, ``script``/``style`` tellen
  niet als tekst, en er wordt nooit een tweede adres uit de pagina opgehaald.
- Selectoren zijn een vaste, kleine subset: ``tag``, ``.klasse``, ``#id``, gecombineerd en met spaties als
  "afstammeling van"; een veld mag eindigen op ``@attribuut``.
- Grenzen op invoer, knopen, nesting, selectorlengte en verwerkingstijd; overschrijding breekt af.
- Een challenge of CAPTCHA wordt gemeld (``challenge_required``) en nooit opgelost of omzeild."""

from __future__ import annotations

import re
import time
from html.parser import HTMLParser
from typing import Any

from mso.features.indexer_engine.adapters.common import CHALLENGE_MARKS, MAX_SEGMENTS, MAX_WALK
from mso.features.indexer_engine.adapters.http_json import MappedAdapter
from mso.features.indexer_engine.contract import AdapterContext, RawPage, SearchQuery
from mso.features.indexer_engine.errors import EngineError
from mso.features.indexer_engine.fetch import MIB
from mso.features.indexer_engine.ratelimit import RateSpec

ALLOWED_CLASSES = frozenset({"K1", "K2", "K3", "K7"})
MAX_BODY = 2 * MIB
MAX_NODES = 50_000
MAX_DEPTH = 128
PARSE_BUDGET_S = 2.0
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track",
                   "wbr"})
_SILENT = frozenset({"script", "style", "template", "noscript"})
# Een nieuwe rij, cel of alinea sluit de vorige van dezelfde soort (HTML laat die sluittags weg).
_IMPLIED = {"li": {"li"}, "tr": {"tr", "td", "th"}, "td": {"td", "th"}, "th": {"td", "th"}, "p": {"p"},
            "option": {"option"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}}
_STEP_RE = re.compile(r"([a-z][a-z0-9]*)?((?:[.#][A-Za-z0-9_-]+)*)")
_ATTR_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,40}")


class _Node:
    __slots__ = ("attrs", "children", "parent", "tag")

    def __init__(self, tag: str, attrs: dict[str, str], parent: _Node | None) -> None:
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: list[_Node | str] = []

    def descendants(self) -> Any:
        stack = [c for c in reversed(self.children) if isinstance(c, _Node)]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(c for c in reversed(node.children) if isinstance(c, _Node))

    def text(self) -> str:
        parts: list[str] = []
        stack: list[_Node | str] = [self]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                parts.append(item)
            elif item.tag not in _SILENT:
                stack.extend(reversed(item.children))
        return " ".join("".join(parts).split())


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = self.current = _Node("#root", {}, None)
        self.depth = self.nodes = 0

    def _close(self) -> None:
        if self.current.parent is not None:
            self.current, self.depth = self.current.parent, self.depth - 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.current.tag in _IMPLIED.get(tag, ()):
            self._close()
            if tag == "tr" and self.current.tag == "tr":
                self._close()
        self.nodes += 1
        if self.nodes > MAX_NODES or self.depth >= MAX_DEPTH:
            raise EngineError("parse_error", "HTML te diep genest of te veel knopen")
        node = _Node(tag, {k: v or "" for k, v in attrs}, self.current)
        self.current.children.append(node)
        if tag not in _VOID:
            self.current, self.depth = node, self.depth + 1

    def handle_endtag(self, tag: str) -> None:
        node: _Node | None = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is None or node.parent is None:
            return                                   # losse sluittag
        while self.current is not node:
            self._close()
        self._close()

    def handle_data(self, data: str) -> None:
        self.current.children.append(data)


def parse_html(body: bytes) -> _Node:
    """Begrensde boom van een HTML-pagina. De klok is hier alleen een waakhond; de uitkomst hangt er niet van af."""
    if len(body) > MAX_BODY:
        raise EngineError("too_large", "Pagina te groot voor de HTML-adapter")
    text, tree, deadline = body.decode("utf-8", "replace"), _Tree(), time.monotonic() + PARSE_BUDGET_S
    try:
        for start in range(0, len(text), 65536):
            tree.feed(text[start:start + 65536])
            if time.monotonic() > deadline:
                raise EngineError("definition_limit", "Tijdgrens van de HTML-verwerking overschreden")
        tree.close()
    except (AssertionError, ValueError, RecursionError):
        raise EngineError("parse_error", "HTML onleesbaar") from None
    return tree.root


def parse_selector(selector: str, *, field: bool = False) -> tuple[tuple[tuple[str, str, frozenset[str]], ...], str]:
    """``tr.release td.title a@href`` → (stappen, attribuut). Alles buiten de subset is een weigering."""
    selector, _, attr = selector.strip().partition("@")
    if attr and not (field and _ATTR_RE.fullmatch(attr)) or "@" in attr:
        raise ValueError(f"ongeldige selector: {selector!r}")
    steps = []
    for part in selector.split():
        m = _STEP_RE.fullmatch(part)
        if not m or not part:
            raise ValueError(f"ongeldige selector: {selector!r}")
        marks = re.findall(r"([.#])([A-Za-z0-9_-]+)", m.group(2))
        ids = [name for mark, name in marks if mark == "#"]
        if len(ids) > 1:
            raise ValueError(f"ongeldige selector: {selector!r}")
        steps.append((m.group(1) or "", ids[0] if ids else "", frozenset(n for mark, n in marks if mark == ".")))
    if not steps and not (field and attr) or len(steps) > MAX_SEGMENTS:
        raise ValueError(f"ongeldige selector: {selector!r}")
    return tuple(steps), attr


def _matches(node: _Node, step: tuple[str, str, frozenset[str]]) -> bool:
    tag, ident, classes = step
    return (not tag or node.tag == tag) and (not ident or node.attrs.get("id") == ident) and (
        not classes or classes <= set(node.attrs.get("class", "").split()))


def select(scope: _Node, steps: tuple[tuple[str, str, frozenset[str]], ...]) -> list[_Node]:
    if not steps:
        return [scope]
    found: list[_Node] = []
    for node in scope.descendants():
        if not _matches(node, steps[-1]):
            continue
        todo, up = len(steps) - 2, node.parent
        while todo >= 0 and up is not None and up is not scope:
            if _matches(up, steps[todo]):
                todo -= 1
            up = up.parent
        if todo < 0:
            found.append(node)
            if len(found) > MAX_WALK:
                raise EngineError("definition_limit", "Selector levert te veel knopen op")
    return found


class HtmlAdapter(MappedAdapter):
    name = "html"

    def _compile(self, path: str, *, field: bool = False) -> Any:
        return parse_selector(path, field=field)

    def limits(self) -> RateSpec:
        return RateSpec(per_minute=6, min_interval_s=2.0, per_host=1)  # terughoudend tegenover een website

    def search(self, ctx: AdapterContext, query: SearchQuery) -> RawPage:
        if ctx.access_class not in ALLOWED_CLASSES:
            raise EngineError("blocked_by_policy", "De HTML-adapter is alleen voor toegestane openbare bronnen")
        return super().search(ctx, query)

    def _rows(self, raw: RawPage) -> list[Any]:
        rows = select(parse_html(raw.body), self.items[0])
        if not rows and any(mark in raw.body[:8192].lower() for mark in CHALLENGE_MARKS):
            raise EngineError("challenge_required", "De bron vraagt een challenge; MSO lost die niet op")
        return rows

    def _values(self, row: Any) -> dict[str, list[Any]]:
        return {name: [n.attrs.get(attr, "") if attr else n.text() for n in select(row, steps)[:20]]
                for name, (steps, attr) in self.paths.items()}
