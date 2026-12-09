"""Cross-cutting security: secret redaction in logs, SSRF guard for outbound URLs, rate limiting."""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import threading
import time
import zlib
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

from mso.config import get_settings

# ------------------------------------------------------------------ redaction
_REDACT_PATTERNS = [
    re.compile(r"(?i)\b(apikey|api_key|x-api-key|token|password|passwd|pass|secret|authorization|cookie|sid|"
                r"nzbkey|passkey|session)(\"?\s*[=:]\s*\"?)([^\s&\"',;]+)"),
    re.compile(r"(?i)(https?://)([^/\s:@]+):([^/\s@]+)@"),  # credentials in URLs
    re.compile(r"(?i)\b(bearer\s+)([a-z0-9._\-]+)"),
    re.compile(r"(\bmgk_|mso_mk_)([A-Za-z0-9_\-]{8,})"),  # sleutels, ook midden in een fouttekst
]


def redact(text: str) -> str:
    if not text:
        return text
    out = _REDACT_PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    out = _REDACT_PATTERNS[1].sub(lambda m: f"{m.group(1)}***:***@", out)
    out = _REDACT_PATTERNS[2].sub(lambda m: f"{m.group(1)}***", out)
    out = _REDACT_PATTERNS[3].sub(lambda m: f"{m.group(1)}***", out)
    return out


class RedactingFilter(logging.Filter):
    """Applied to every handler: no API key, password or passkey ever reaches a log line."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg = redact(msg)
        record.args = ()
        return True


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if not any(isinstance(f, RedactingFilter) for h in root.handlers for f in h.filters):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.addFilter(RedactingFilter())
        root.handlers = [handler]
    root.setLevel(level)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


# ------------------------------------------------------------------ SSRF guard
class UnsafeTarget(ValueError):
    """Outbound URL refused (reason in message, Dutch)."""

    def __init__(self, message: str, code: str = "ssrf_blocked") -> None:
        super().__init__(message)
        self.code = code


# Never reachable: cloud metadata/link-local, multicast, unspecified, broadcast.
_ALWAYS_BLOCKED = [ipaddress.ip_network(n) for n in (
    "169.254.0.0/16", "fe80::/10", "0.0.0.0/8", "224.0.0.0/4", "ff00::/8", "255.255.255.255/32",
    "100.100.100.200/32", "fd00:ec2::254/128",
    "::/128",  # onbepaald IPv6-adres: komt net als 0.0.0.0 uit op de eigen machine (audit N5, N1)
)]
_LOOPBACK = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]


def check_url(url: str, *, purpose: str = "connector", resolve: bool = True) -> str:
    """Validate an outbound URL. LAN (RFC1918) targets are allowed — the app talks to LAN services —
    but metadata/link-local, non-HTTP(S) schemes, embedded credentials and (by default) loopback are not.
    Returns the normalised URL (no trailing slash)."""
    settings = get_settings()
    try:
        parts = urlsplit(url.strip())
    except ValueError as exc:
        raise UnsafeTarget(f"Ongeldige URL ({purpose})", "invalid_url") from exc
    if parts.scheme not in {"http", "https"}:
        raise UnsafeTarget("Alleen http:// en https:// zijn toegestaan", "invalid_scheme")
    if not parts.hostname:
        raise UnsafeTarget("URL mist een hostnaam", "invalid_url")
    if parts.username or parts.password:
        raise UnsafeTarget("Inloggegevens horen niet in de URL; gebruik de geheimvelden", "credentials_in_url")
    host = parts.hostname
    if host.lower() in {h.lower() for h in settings.ssrf_extra_blocked}:
        raise UnsafeTarget(f"Host {host} is geblokkeerd door MSO_SSRF_BLOCK")
    addresses: list[str] = []
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        if resolve:
            try:
                infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80),
                                           proto=socket.IPPROTO_TCP)
                addresses = sorted({str(info[4][0]) for info in infos})
            except socket.gaierror as exc:
                raise UnsafeTarget(f"Host {host} is niet te resolven", "dns_failure") from exc
    for addr in addresses:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if any(ip in net for net in _ALWAYS_BLOCKED):
            raise UnsafeTarget(f"Adres {ip} (link-local/metadata/multicast) is nooit toegestaan")
        if any(ip in net for net in _LOOPBACK) and not settings.allow_loopback_targets:
            raise UnsafeTarget(
                "Loopback-adressen zijn uitgeschakeld; gebruik de LAN- of containernaam van de dienst",
                "loopback_blocked")
    return url.strip().rstrip("/")


# ------------------------------------------------------------------ rate limiting
class RateLimiter:
    """Sliding-window limiter per (bucket, key). In-process; one API process per stack."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, bucket: str, key: str, limit: int, window_s: float) -> tuple[bool, float]:
        now = time.monotonic()
        with self._lock:
            q = self._hits[(bucket, key)]
            while q and q[0] <= now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False, max(0.0, q[0] + window_s - now)
            q.append(now)
            return True, 0.0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


# ------------------------------------------------------------------ uitgaand: vastpinnen en begrensd lezen
# Voor de ophaallaag van de indexer-engine (dreigingsmodel 4.2 en 4.5). ``check_url`` hierboven blijft ongewijzigd.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def resolve_pinned(url: str, *, purpose: str = "indexer", public_only: bool = False,
                   resolver: Callable[[str, int], Iterable[str]] | None = None) -> list[str]:
    """Los de host precies één keer op, controleer álle adressen en geef ze terug.

    De aanroeper verbindt met het eerste teruggegeven adres (vastgepind) en gebruikt de naam alleen nog voor
    TLS en ``Host``; zo kan de naam tussen controle en verbinding niet van adres wisselen (DNS-rebinding).
    ``public_only`` weigert elk niet-publiek adres (privé, gedeelde adresruimte, uniek lokaal, loopback)."""
    check_url(url, purpose=purpose, resolve=False)
    parts = urlsplit(url.strip())
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        # Vaste volgorde: dezelfde antwoorden geven altijd hetzelfde vastgepinde adres.
        found = list(resolver(host, port)) if resolver else sorted(
            {str(info[4][0]) for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)})
    except (socket.gaierror, UnicodeError) as exc:
        raise UnsafeTarget(f"Host {host} is niet te resolven", "dns_failure") from exc
    if not found:
        raise UnsafeTarget(f"Host {host} is niet te resolven", "dns_failure")
    allow_loopback = get_settings().allow_loopback_targets
    addresses: list[str] = []
    for addr in found:
        try:
            ip = ipaddress.ip_address(str(addr).split("%")[0])
        except ValueError as exc:
            raise UnsafeTarget(f"Host {host} gaf een ongeldig adres", "dns_failure") from exc
        ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:10.0.0.1 telt als 10.0.0.1
        if any(ip.version == net.version and ip in net for net in _ALWAYS_BLOCKED):
            raise UnsafeTarget(f"Adres {ip} (link-local/metadata/multicast) is nooit toegestaan")
        if public_only and (not ip.is_global or (ip.version == 6 and ip in _NAT64)):
            raise UnsafeTarget(f"Host {host} wijst naar een niet-publiek adres", "not_public")
        if ip.is_loopback and not allow_loopback:
            raise UnsafeTarget(
                "Loopback-adressen zijn uitgeschakeld; gebruik de LAN- of containernaam van de dienst",
                "loopback_blocked")
        addresses.append(str(ip))
    return addresses


class BodyTooLarge(ValueError):
    """Het antwoord overschrijdt de harde grens (ook ná decompressie)."""


def read_bounded(chunks: Iterable[bytes], limit: int, encoding: str = "") -> bytes:
    """Lees een gestreamd antwoord tot hooguit ``limit`` bytes, gemeten ná decompressie.

    ``chunks`` zijn de ruwe (nog gecomprimeerde) stukken. Alleen ``gzip`` en ``deflate`` worden uitgepakt, in
    stappen die nooit meer dan de resterende ruimte opleveren; een bom kost dus hooguit ``limit`` geheugen."""
    encoding = encoding.strip().lower()
    if encoding in ("", "identity"):
        unpack = None
    elif encoding in ("gzip", "x-gzip"):
        unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        unpack = zlib.decompressobj()
    else:
        raise ValueError("Niet-ondersteunde Content-Encoding")
    out = bytearray()
    for chunk in chunks:
        if unpack is None:
            out += chunk
        else:
            data = chunk
            while data:
                try:
                    out += unpack.decompress(data, limit + 1 - len(out))
                except zlib.error as exc:
                    raise ValueError("Onleesbare gecomprimeerde inhoud") from exc
                if len(out) > limit:
                    raise BodyTooLarge("Antwoord te groot")
                data = unpack.unconsumed_tail
        if len(out) > limit:
            raise BodyTooLarge("Antwoord te groot")
    return bytes(out)
