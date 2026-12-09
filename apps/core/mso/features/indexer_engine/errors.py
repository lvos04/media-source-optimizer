"""Foutklassen van de engine (architectuur §4.5) en de standaardindeling van fouten en antwoorden."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from mso.features.search.models import SOURCE_STATUSES
from mso.security import BodyTooLarge, UnsafeTarget

NEW_STATUSES = ("quota_exhausted", "breaker_open", "parse_error", "definition_limit", "blocked_by_policy",
                "challenge_required", "too_large")
STATUSES = SOURCE_STATUSES + NEW_STATUSES
# Alleen deze tellen als storing van de bron (stroomonderbreker, beschikbaarheid).
FAILURE_STATUSES = frozenset({"timeout", "error", "unavailable"})
# Deze worden nooit herhaald: de eigenaar moet iets doen ("Wacht op jou").
OWNER_STATUSES = frozenset({"auth_error", "quota_exhausted", "challenge_required"})
MAX_RETRY_AFTER_S = 86400.0


@dataclass(frozen=True)
class SourceError:
    status: str
    message: str = ""
    retry_after_s: float | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"onbekende foutklasse: {self.status}")

    @property
    def is_failure(self) -> bool:
        return self.status in FAILURE_STATUSES

    @property
    def needs_owner(self) -> bool:
        return self.status in OWNER_STATUSES


class EngineError(Exception):
    """Fout met een vaste klasse. De tekst bevat nooit een stuk antwoord, een volledig adres of een geheim."""

    def __init__(self, status: str, message: str = "", retry_after_s: float | None = None) -> None:
        super().__init__(message or status)
        self.error = SourceError(status, message, retry_after_s)
        self.recorded = False  # al geteld door de stroomonderbreker (ctx.fetch)

    @property
    def status(self) -> str:
        return self.error.status


def retry_after(headers: Any, now: datetime | None = None) -> float | None:
    """``Retry-After`` in seconden (getal of HTTP-datum), begrensd op een dag; onleesbaar → ``None``."""
    raw = (headers.get("retry-after") or "").strip() if headers is not None else ""
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            when = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    if seconds != seconds:  # NaN
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_S)


def classify(exc_or_response: Any) -> SourceError:
    """Standaardindeling; een adapter mag verfijnen (bijv. Newznab-foutcodes) en valt hierop terug."""
    x = exc_or_response
    if isinstance(x, SourceError):
        return x
    if isinstance(x, EngineError):
        return x.error
    if isinstance(x, UnsafeTarget):
        if x.code == "dns_failure":
            return SourceError("unavailable", "Host is niet te resolven")
        return SourceError("blocked_by_policy", "Adres geweigerd door het uitgaande beleid")
    if isinstance(x, BodyTooLarge):
        return SourceError("too_large", "Antwoord te groot")
    if isinstance(x, httpx.TimeoutException):
        return SourceError("timeout", "Time-out")
    if isinstance(x, httpx.TransportError):
        return SourceError("unavailable", "Verbinding mislukt")
    if isinstance(x, BaseException):
        return SourceError("error", f"Onverwachte fout ({type(x).__name__})")
    code = getattr(x, "status", None)
    if not isinstance(code, int):
        code = getattr(x, "status_code", None)
    if not isinstance(code, int):
        return SourceError("error", "Onbekend antwoord")
    headers = getattr(x, "headers", None)
    if getattr(x, "challenge", False):
        return SourceError("challenge_required", "De bron vraagt een challenge; MSO lost die niet op")
    if 200 <= code < 300:
        return SourceError("ok")
    if code in (401, 403):
        return SourceError("auth_error", f"Toegang geweigerd (HTTP {code})")
    if code == 429:
        return SourceError("rate_limited", "De bron begrenst het aantal verzoeken", retry_after(headers))
    if code in (408, 504):
        return SourceError("timeout", f"Time-out bij de bron (HTTP {code})")
    if code >= 500:
        return SourceError("unavailable", f"Bron niet beschikbaar (HTTP {code})", retry_after(headers))
    return SourceError("error", f"Onverwacht antwoord (HTTP {code})")
