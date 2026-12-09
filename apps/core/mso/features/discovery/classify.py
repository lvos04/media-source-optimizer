"""Toegangsclassificatie K1–K8 (architectuur §5.2). Zuiver: geen database, geen netwerk.

Elke catalogusregel krijgt precies één klasse; elk signaal levert een klasse en de strengste wint.
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

# klasse → (naam, betekenis, wat MSO zelf mag)
CLASSES: dict[str, tuple[str, str, str]] = {
    "K1": ("Open", "publiek, geen account, geen sleutel", "toevoegen, beproeven, activeren, weer uitzetten"),
    "K2": ("Gratis account", "gratis, open inschrijving; het account maakt de gebruiker zelf",
           "voorstellen; wacht op de sleutel of het cookie van de gebruiker"),
    "K3": ("Gratis met limiet", "gratis account met dagquotum of beperkte functies",
           "als K2; plant binnen het quotum"),
    "K4": ("Betaald", "abonnement, VIP of eenmalige betaling",
           "alleen adviseren met onderbouwing; nooit afsluiten of opzeggen"),
    "K5": ("Op uitnodiging", "gesloten inschrijving", "alleen tonen als mogelijkheid; geen actie"),
    "K6": ("Privé met verplichting", "privétracker met ratio- of seedverplichting",
           "alleen na keuze van de gebruiker"),
    "K7": ("Eigen beheer", "door de gebruiker zelf gehost", "alleen op een door de beheerder ingevoerd adres"),
    "K8": ("Geblokkeerd", "challenge, verbod op geautomatiseerd gebruik, onbekende of onverenigbare licentie, "
           "onbekende herkomst of veiligheidsbezwaar", "niets; niet te activeren"),
}
STRICTNESS = ("K1", "K7", "K2", "K3", "K4", "K5", "K6", "K8")  # oplopend: de laatste is de strengste

# Indexerkosten (§13): welke klassen gratis zijn. Usenet-providers vallen hier nooit onder (§5.6).
COST_KIND = {"K1": "gratis", "K2": "gratis", "K3": "gratis", "K7": "gratis", "K4": "betaald",
             "K5": "verplichting", "K6": "verplichting", "K8": "geblokkeerd"}

# SPDX-aanduidingen die met GPL-3.0 (zonder "of later") te verenigen zijn. GPL-2.0-only staat er bewust niet in.
ALLOWED_LICENSES = frozenset({
    "GPL-3.0-only", "GPL-3.0-or-later", "GPL-2.0-or-later", "LGPL-2.1-or-later", "LGPL-3.0-only",
    "LGPL-3.0-or-later", "MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "CC0-1.0", "Unlicense",
})
# Projecten waarvan de licentie nog niet in het eigen licentiebestand is nagelezen (checklist L-1): geblokkeerd.
UNVERIFIED_PROJECTS = ("jackett", "prowlarr", "cardigann")
PROVENANCE_FIELDS = ("source", "version", "retrieved", "license", "sha256", "modified")

_ACCESS_KIND = {"open": "K1", "free_account": "K2", "free_limited": "K3", "freemium": "K3", "paid": "K4",
                "invite": "K5", "private": "K6"}
_LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".home", ".localdomain", ".home.arpa")


def public_address(url: str) -> str | None:
    """None als het adres publiek oogt, anders de reden. Zonder DNS.

    shortcut: namen worden hier niet opgelost; de ophaallaag (S1) dwingt het opgeloste adres per verzoek af.
    """
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return "ongeldig adres"
    if parts.scheme not in ("http", "https") or not host:
        return "alleen http(s)-adressen met een hostnaam"
    if parts.username or parts.password:
        return "inloggegevens in het adres"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
            return "naam op het eigen netwerk"
        return None
    return None if ip.is_global else "adres op het eigen netwerk of gereserveerd"


def classify(entry: dict[str, Any], *, trust: str) -> tuple[str, str]:
    """(klasse, reden) voor één catalogusregel. ``trust``: meegeleverd | kanaal | beheerder."""
    access: dict[str, Any] = entry.get("access") or {}
    prov: dict[str, Any] = entry.get("provenance") or {}
    signals: list[tuple[str, str]] = []

    missing = [f for f in PROVENANCE_FIELDS if prov.get(f) in (None, "")]
    if missing:
        signals.append(("K8", "herkomst onvolledig: " + ", ".join(missing)))
    elif prov["license"] not in ALLOWED_LICENSES:
        signals.append(("K8", f"licentie {prov['license']} is onbekend of niet te verenigen met GPL-3.0"))
    if any(p in str(prov.get("source") or "").lower() for p in UNVERIFIED_PROJECTS):
        signals.append(("K8", "licentie van het bronproject is nog niet nagelezen"))
    if access.get("challenge"):
        signals.append(("K8", "de bron vraagt een challenge of CAPTCHA; dat lost MSO nooit op"))
    if access.get("automation_forbidden"):
        signals.append(("K8", "de voorwaarden verbieden geautomatiseerd gebruik"))
    if access.get("security_concern"):
        signals.append(("K8", "veiligheidsbezwaar: " + str(access["security_concern"])))

    kind = access.get("kind")
    self_hosted = kind == "self_hosted"
    if self_hosted:
        signals.append(("K7", "eigen beheer op een door de beheerder ingevoerd adres") if trust == "beheerder"
                       else ("K8", "eigen beheer kan alleen door de beheerder zelf worden ingevoerd"))
    elif kind in _ACCESS_KIND:
        signals.append((_ACCESS_KIND[kind], f"opgegeven toegang: {kind}"))
    else:
        signals.append(("K8", "toegang onbekend"))
    address = public_address(str(entry.get("url") or ""))
    if address and not (self_hosted and trust == "beheerder" and "eigen netwerk" in address):
        signals.append(("K8", f"adres geweigerd: {address}"))

    needs_account = bool(access.get("account") or access.get("api_key"))
    if needs_account:
        signals.append(("K2", "account of sleutel nodig"))
    if needs_account and int(access.get("daily_quota") or 0) > 0:
        signals.append(("K3", "dagquotum"))
    if access.get("paid"):
        signals.append(("K4", "betaling nodig"))
    if access.get("invite_only"):
        signals.append(("K5", "alleen op uitnodiging"))
    if access.get("ratio_required") or access.get("seed_obligation"):
        signals.append(("K6", "ratio- of seedverplichting"))

    cls = max((s[0] for s in signals), key=STRICTNESS.index)
    return cls, "; ".join(dict.fromkeys(reason for c, reason in signals if c == cls))
