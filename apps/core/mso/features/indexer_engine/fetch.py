"""Veilige uitgaande ophaallaag: de enige uitgang van de engine naar indexers (architectuur §4.2).

- adrescontrole per bron en verbinding met het gecontroleerde, vastgepinde adres (dreigingsmodel 4.1, 4.2);
- doorverwijzingen alleen als de adapter ze declareert, hooguit 3, elk doel opnieuw gecontroleerd, nooit naar
  een lager schema, geheimen alleen naar de eigen oorsprong (4.3, 4.8);
- gestreamd lezen met een harde grens ná decompressie en aparte tijdgrenzen (4.5);
- één XML-ingang zonder DTD, entiteiten of externe verwijzingen (4.4);
- fouten noemen alleen schema en host en nooit een stuk antwoord (4.9).

Herhaalt nooit zelf: herhalen gebeurt op één laag, de orchestrator (4.17). Stuurt geen ``X-MSO-Trace``."""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from mso.connectors.base import USER_AGENT
from mso.features.indexer_engine.errors import EngineError, classify
from mso.security import BodyTooLarge, UnsafeTarget, read_bounded, redact, resolve_pinned

MIB = 1024 * 1024
LIMITS = {"search": 8 * MIB, "nzb": 16 * MIB, "torrent": 10 * MIB}
CATALOG_PORTS = frozenset({80, 443, 8080, 8443})  # vaste poortlijst voor bronnen die alleen publiek mogen
MAX_REDIRECTS = 3
MAX_XML_NODES = 200_000
MAX_DEPTH = 64
_CHALLENGE_MARKS = (b"captcha", b"cf-chl", b"challenge-platform", b"cf_chl_")
_REDIRECTS = {301, 302, 303, 307, 308}


@dataclass(frozen=True)
class FetchPolicy:
    public_only: bool = True                     # False alleen voor klasse K7 (eigen beheer, LAN toegestaan)
    max_redirects: int = 0                       # alleen waar de adapter het declareert (downloadresolutie)
    allowed_hosts: frozenset[str] | None = None  # definities: alleen de gedeclareerde hosts


@dataclass(frozen=True)
class Timeouts:
    connect_s: float = 5.0
    first_byte_s: float = 15.0
    total_s: float = 30.0


@dataclass(frozen=True)
class Secrets:
    """Geheimen van één indexer; ze gaan alleen mee naar de oorsprong (schema, host, poort) van het eerste adres."""

    params: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    cookies: Mapping[str, str] = field(default_factory=dict)

    def values(self) -> list[str]:
        return [v for part in (self.params, self.headers, self.cookies) for v in part.values() if v]

    def __repr__(self) -> str:
        return "Secrets(***)"


@dataclass
class FetchResult:
    status: int
    headers: dict[str, str]
    body: bytes = b""
    origin: str = ""             # schema://host van het laatste doel, zonder pad, query of geheim
    magnet: str | None = None    # doorverwijzing naar een magnet: gegeven, niet gevolgd
    challenge: bool = False
    hops: int = 0

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()


def safe_origin(url: str) -> str:
    try:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.hostname or ''}"
    except ValueError:
        return ""


def scrub(text: str, secrets: Iterable[str] = ()) -> str:
    """Haal de letterlijke geheimen van de bron uit een tekst en pas daarna de gewone redactie toe."""
    for value in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(value, "***")
    return redact(text)


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)


def _timed(chunks: Iterable[bytes], deadline: float, clock: Callable[[], float]) -> Iterator[bytes]:
    for chunk in chunks:
        if clock() > deadline:
            raise EngineError("timeout", "Totale tijdgrens van het verzoek overschreden")
        yield chunk


def fetch(url: str, *, policy: FetchPolicy | None = None, kind: str = "search",
          params: Mapping[str, str] | None = None, headers: Mapping[str, str] | None = None,
          secrets: Secrets | None = None, timeouts: Timeouts | None = None,
          transport: httpx.BaseTransport | None = None,
          resolver: Callable[[str, int], Iterable[str]] | None = None,
          clock: Callable[[], float] = time.monotonic) -> FetchResult:
    """Eén GET via de veilige uitgang. Geeft elk HTTP-antwoord terug (ook 4xx/5xx); weigeringen en
    transportfouten komen als ``EngineError`` met een vaste klasse."""
    policy, secrets, timeouts = policy or FetchPolicy(), secrets or Secrets(), timeouts or Timeouts()
    limit = LIMITS[kind]
    max_hops = min(max(policy.max_redirects, 0), MAX_REDIRECTS)
    deadline = clock() + timeouts.total_s
    timeout = httpx.Timeout(connect=timeouts.connect_s, read=timeouts.first_byte_s, write=timeouts.connect_s,
                            pool=timeouts.connect_s)
    try:
        current = str(httpx.URL(url).copy_merge_params(dict(params))) if params else url
    except httpx.InvalidURL:
        raise EngineError("error", "Ongeldig adres") from None
    first: tuple[str, str, int] | None = None
    last_scheme = ""
    seen: set[str] = set()
    for hop in range(max_hops + 1):
        where = safe_origin(current)
        if current in seen:
            raise EngineError("error", f"Doorverwijzing in een kring bij {where}")
        seen.add(current)
        try:
            addresses = resolve_pinned(current, public_only=policy.public_only, resolver=resolver)
        except UnsafeTarget as exc:
            raise EngineError(classify(exc).status, f"{classify(exc).message}: {where}") from None
        scheme, host, port = _origin(current)
        if policy.public_only and port not in CATALOG_PORTS:
            raise EngineError("blocked_by_policy", f"Poort {port} is niet toegestaan voor deze bron: {where}")
        if policy.allowed_hosts is not None and host not in policy.allowed_hosts:
            raise EngineError("blocked_by_policy", f"Host hoort niet bij de gedeclareerde adressen: {where}")
        if last_scheme == "https" and scheme != "https":
            raise EngineError("blocked_by_policy", f"Doorverwijzing naar een lager schema geweigerd: {where}")
        first, last_scheme = first or (scheme, host, port), scheme
        own = (scheme, host, port) == first
        default_port = port == (443 if scheme == "https" else 80)
        send = {k: v for k, v in (headers or {}).items() if k.lower() not in ("host", "cookie", "accept-encoding")}
        send.update({"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate",
                     "Host": host if default_port else f"{host}:{port}"})
        if own:
            send.update(secrets.headers)
            if secrets.cookies:
                send["Cookie"] = "; ".join(f"{k}={v}" for k, v in secrets.cookies.items())
        try:
            target = httpx.URL(current).copy_with(host=addresses[0])  # vastgepind: geen tweede naamsopvraag
            if own and secrets.params:
                target = target.copy_merge_params(dict(secrets.params))
            # Nieuwe client per verzoek: geen hergebruik van een verbinding over een naamswissel, geen
            # cookiepot, geen proxy uit de omgeving (die zou het vastpinnen omzeilen).
            with httpx.Client(transport=transport, timeout=timeout, follow_redirects=False,
                              trust_env=False) as client, client.stream(
                    "GET", target, headers=send,
                    extensions={"sni_hostname": host} if scheme == "https" else {}) as response:
                location = response.headers.get("location", "")
                if response.status_code in _REDIRECTS and location:
                    if hop >= max_hops:
                        raise EngineError("error", f"Doorverwijzing niet toegestaan of keten te lang bij {where}")
                    nxt = urljoin(current, location)
                    if nxt.lower().startswith("magnet:"):
                        return FetchResult(response.status_code, {}, origin=where, magnet=nxt, hops=hop)
                    current = nxt
                    continue
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > limit and not response.headers.get("content-encoding"):
                    raise BodyTooLarge("Antwoord te groot")
                body = read_bounded(_timed(response.iter_raw(), deadline, clock), limit,
                                    response.headers.get("content-encoding", ""))
                result = FetchResult(response.status_code, {k.lower(): v for k, v in response.headers.items()},
                                     body, origin=where, hops=hop)
        except EngineError:
            raise
        except httpx.InvalidURL:
            raise EngineError("error", f"Ongeldig adres bij {where}") from None
        except BodyTooLarge:
            raise EngineError("too_large", f"Antwoord van {where} is groter dan {limit // MIB} MiB") from None
        except ValueError:
            raise EngineError("parse_error", f"Onleesbare of niet-ondersteunde codering van {where}") from None
        except httpx.HTTPError as exc:
            err = classify(exc)
            raise EngineError(err.status, f"{err.message}: {where}") from None
        result.challenge = result.headers.get("cf-mitigated", "").lower() == "challenge" or (
            result.status in (403, 503) and any(m in result.body[:4096].lower() for m in _CHALLENGE_MARKS))
        return result
    raise EngineError("error", "Doorverwijzing niet toegestaan of keten te lang")


XINCLUDE = "{http://www.w3.org/2001/XInclude}"


# ------------------------------------------------------------------ één ingang voor XML en JSON
def parse_xml(body: bytes, *, max_nodes: int = MAX_XML_NODES, max_depth: int = MAX_DEPTH) -> Any:
    """De enige XML-ingang voor adapters: geen DTD, geen entiteiten, geen externe verwijzingen, geen XInclude,
    begrensd in aantal knopen en nestdiepte. Geeft het wortelelement; elke afwijking is ``parse_error``."""
    root, depth, nodes = None, 0, 0
    try:
        for event, element in SafeET.iterparse(io.BytesIO(body), events=("start", "end"), forbid_dtd=True,
                                               forbid_entities=True, forbid_external=True):
            if event == "end":
                depth -= 1
                continue
            depth, nodes = depth + 1, nodes + 1
            if root is None:
                root = element
            if depth > max_depth or nodes > max_nodes:
                raise EngineError("parse_error", "XML te diep genest of te veel knopen")
            if isinstance(element.tag, str) and element.tag.startswith(XINCLUDE):
                raise EngineError("parse_error", "XML geweigerd of onleesbaar")  # nooit een ander document inlezen
    except EngineError:
        raise
    except (DefusedXmlException, SyntaxError, ValueError, LookupError):
        raise EngineError("parse_error", "XML geweigerd of onleesbaar") from None
    if root is None:
        raise EngineError("parse_error", "Leeg XML-antwoord")
    return root


def parse_json(body: bytes, *, max_depth: int = MAX_DEPTH) -> Any:
    """JSON met een grens op de nestdiepte; elke afwijking is ``parse_error``."""
    depth, in_string, escaped = 0, False, False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):
            depth += 1
            if depth > max_depth:
                raise EngineError("parse_error", "JSON te diep genest")
        elif byte in (0x5D, 0x7D):
            depth -= 1
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise EngineError("parse_error", "JSON onleesbaar") from None
