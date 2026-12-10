"""C1.3-MSO-01 / C1.3-ALG-01: drifttest van de byte-gelijke kopie van het platformcontract (contract 1.4, kop en §10).

``docs/platform-v2/PLATFORM_CONTRACTEN.md``, ``docs/platform-v2/CONTRACT_1.3_CONFORMITEIT.md`` en
``docs/platform-v2/CONTRACT_1.4_CONFORMITEIT.md`` zijn byte-gelijk aan
``lvos04/ai-server-manager`` op de vaste bron-commit hieronder. Een repo past een kopie nooit aan; een nieuwe kopie
overnemen is een stap van de orkestratie (``scripts/bronkopie.py bijwerken --soort contract``). Staat de bron naast deze
repo uitgecheckt (zoals in de bouwomgeving), dan wordt ook de inhoud op die commit nagerekend; de vergelijking met de
bron op Forgejo doet CI (``scripts/bronkopie.py vergelijk --online``, job python).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PV2 = ROOT / "docs" / "platform-v2"
BRON_REPO = "lvos04/ai-server-manager"
#: vaste bron-commit (branch ccr-c133d7a0-kuz1cv); contract 1.4 met het blok model_app (Gate P5, G-35); de
#: conformiteitslijst 1.3 is op deze commit ongewijzigd; de conformiteitslijst 1.4 is erbij gekomen (Gate P5 ronde 2)
BRON_COMMIT = "59e30bf8adae4b8fb97fca3d98ae234c9efb7a0d"
PINS = {
    "PLATFORM_CONTRACTEN.md": "bdf7c0db1427988625d4f89861c96d92918142ce022102139a6945adb8f96c38",
    "CONTRACT_1.3_CONFORMITEIT.md": "b5ebba073a8fe8beb715d58e6760feae38e33ad445956d107e64840133dd7924",
    "CONTRACT_1.4_CONFORMITEIT.md": "416fc2f6312eaa34c5e5d06d9ea2a0ff22ac92cb47759d4d5a35c3f20377bd22",
}
NAAST = ROOT.parent / "ai-server-manager"


@pytest.mark.parametrize(("naam", "digest"), sorted(PINS.items()))
def test_kopie_is_byte_gelijk_aan_de_bron_commit(naam: str, digest: str) -> None:
    data = (PV2 / naam).read_bytes()
    assert hashlib.sha256(data).hexdigest() == digest, (
        f"{naam} wijkt af van {BRON_REPO}@{BRON_COMMIT[:12]} — nooit lokaal aanpassen; nieuwe kopie via "
        "scripts/bronkopie.py bijwerken --soort contract"
    )


def test_kopie_is_contract_1_4() -> None:
    tekst = (PV2 / "PLATFORM_CONTRACTEN.md").read_text(encoding="utf-8")
    assert "Versie: `contracts 1.4`" in tekst
    lijst = (PV2 / "CONTRACT_1.3_CONFORMITEIT.md").read_text(encoding="utf-8")
    assert lijst.startswith("# Conformiteit met contract 1.3")
    assert "## 7. media-source-optimizer" in lijst
    lijst_14 = (PV2 / "CONTRACT_1.4_CONFORMITEIT.md").read_text(encoding="utf-8")
    assert lijst_14.startswith("# Conformiteit met contract 1.4")


def test_pinbestand_noemt_dezelfde_commit_en_sha256() -> None:
    pin = json.loads((PV2 / "HERKOMST_CONTRACT.json").read_text(encoding="utf-8"))
    assert pin["soort"] == "contract" and pin["versie"] == "1.4"
    assert pin["bron_repo"] == BRON_REPO and pin["bron_commit"] == BRON_COMMIT
    assert {Path(b["kopie"]).name: b["sha256"] for b in pin["bestanden"]} == PINS
    assert all(b["kopie"] == b["bron"] and b["kop"] is None for b in pin["bestanden"])


@pytest.mark.skipif(not (NAAST / ".git").exists(), reason="bron ai-server-manager niet naast deze repo uitgecheckt")
@pytest.mark.parametrize(("naam", "digest"), sorted(PINS.items()))
def test_bron_commit_heeft_de_gepinde_inhoud(naam: str, digest: str) -> None:
    proc = subprocess.run(
        ["git", "-C", str(NAAST), "show", f"{BRON_COMMIT}:docs/platform-v2/{naam}"],
        capture_output=True, check=False, timeout=60,
    )
    if proc.returncode != 0:
        pytest.skip(f"bron-commit {BRON_COMMIT[:12]} niet in de naastliggende checkout: {proc.stderr[:120]!r}")
    assert hashlib.sha256(proc.stdout).hexdigest() == digest
