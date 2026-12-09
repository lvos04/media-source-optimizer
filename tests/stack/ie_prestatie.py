"""Schaalbaarheidsharnas voor de indexer-engine (spoor S8-4, A §15.3). Meet tegen de MOCK ``indexer_farm``.

Per schaal (10, 50, 100, 250, 500 gesimuleerde indexers) start het harnas een verse farm als apart proces, stelt
een vaste set zoekvragen en legt vast wat er werkelijk gemeten is: p50/p95 per verzoek en per zoekvraag, doorvoer,
uitgaande verzoeken (geteld bij de aanroeper én bij de farm), status per klasse en piekgeheugen. Er staat geen
enkel meetgetal in dit bestand; de streefwaarden uit A §15.1 worden alleen ter vergelijking naast de meting gezet.

Wat dit WEL en NIET meet (eerlijk lezen):

- De standaard-``zoeker`` is een referentie-uitwaaiering (draden, hooguit ``--gelijktijdig`` tegelijk) die **alle**
  bronnen bevraagt. Het is niet de engine: die bestond bij het schrijven nog niet. De cijfers zijn dus een
  nulmeting van simulator plus kale ophaalroute, zonder selectie, limiter of stroomonderbreker. Voor G3-5 geeft
  de aanroeper de engine mee als ``zoeker``.
- Geheugen: ``piek_heap_proef_mib`` is de Python-heap van dit proces (tracemalloc, per schaal teruggezet);
  ``piek_rss_farm_mib`` is de hoogste RSS van het farmproces (``VmHWM``, vers proces per schaal, alleen Linux).
  Geen van beide is het geheugen van de MSO-worker. Databasegrootte wordt niet gemeten (er is geen database).
- Loopback op één machine: netwerkvertraging bestaat alleen als het ingestelde gedrag van de farm.

Gebruik (zware run: via het testslot): ``python tests/stack/ie_prestatie.py [--schalen 10,50] [--uit map]``.
Schrijft ``ie-prestatie.json`` en ``ie-prestatie.md`` in ``--uit`` (standaard ``docs/test-evidence``).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import socket
import subprocess
import sys
import time
import tracemalloc
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from defusedxml import ElementTree as DET

REPO = Path(__file__).resolve().parents[2]
SCHALEN = (10, 50, 100, 250, 500)
# Vaste zoekvragen; ze raken de fixtures van de Newznab-mock (film, serie, anime) en één vraag zonder treffers.
VRAGEN = ("expanse", "frieren", "dune part two", "suzume", "1080p", "bestaat-niet-xyz")
# Streefwaarden uit INDEXER_ENGINE_ARCHITECTURE.md §15.1 (geen metingen): schaal -> (p95 s, extra geheugen MiB).
STREEF = {10: (5, 50), 50: (6, 80), 100: (6, 100), 250: (7, 150), 500: (8, 200)}

Zoeker = Callable[[httpx.Client, str, dict[str, Any], str, str], tuple[str, int]]


def percentiel(waarden: list[float], p: float) -> float:
    """Nearest-rank-percentiel; lege lijst → 0.0."""
    if not waarden:
        return 0.0
    gesorteerd = sorted(waarden)
    return gesorteerd[max(0, min(len(gesorteerd), math.ceil(p / 100 * len(gesorteerd))) - 1)]


def referentie_zoeker(
    client: httpx.Client, base: str, bron: dict[str, Any], vraag: str, apikey: str
) -> tuple[str, int]:
    """Eén verzoek naar één bron; geeft (statusklasse uit A §4.5, ontvangen bytes). Herhaalt nooit."""
    params = {"q": vraag}
    if bron["soort"] in ("newznab", "torznab"):
        params |= {"t": "search", "apikey": apikey}
    try:
        r = client.get(base + bron["zoekpad"], params=params)
    except httpx.TimeoutException:
        return "timeout", 0
    except httpx.HTTPError:
        return "unavailable", 0
    n = len(r.content)
    if r.status_code == 429:
        return ("quota_exhausted" if int(r.headers.get("retry-after", "0") or 0) >= 3600 else "rate_limited"), n
    if r.status_code >= 400:
        return "error", n
    try:
        if bron["soort"] == "json":
            aantal = len(json.loads(r.content)["results"])
        elif bron["soort"] == "html":
            if not r.content.rstrip().endswith(b"</html>"):
                raise ValueError("afgebroken html")
            aantal = len(re.findall(rb'<tr class="release">', r.content))
        else:
            aantal = len(DET.fromstring(r.content).findall("./channel/item"))
    except Exception:
        return "parse_error", n
    return ("ok" if aantal else "empty"), n


def _vrije_poort() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _vm_hwm_mib(pid: int) -> float | None:
    try:
        tekst = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None
    m = re.search(r"VmHWM:\s+(\d+) kB", tekst)
    return round(int(m.group(1)) / 1024, 1) if m else None


class Farm:
    """Start de MOCK-farm als apart proces op loopback en ruimt hem weer op."""

    def __init__(self, count: int, seed: int, mix: str | None, faults: dict[str, Any]) -> None:
        self.poort = _vrije_poort()
        self.base = f"http://127.0.0.1:{self.poort}"
        cmd = [
            sys.executable,
            "-m",
            "msomocks.indexer_farm",
            "--port",
            str(self.poort),
            "--count",
            str(count),
            "--seed",
            str(seed),
        ]
        if mix:
            cmd += ["--mix", mix]
        for k, v in faults.items():
            cmd += ["--fault", f"{k}={v}"]
        env = os.environ | {"PYTHONPATH": str(REPO / "apps" / "mocks")}
        self.proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def __enter__(self) -> Farm:
        grens = time.monotonic() + 30
        while time.monotonic() < grens:
            if self.proc.poll() is not None:
                raise RuntimeError(f"farm gestopt bij de start: {self.proc.stderr.read().decode()[-500:]}")
            try:
                httpx.get(self.base + "/_farm/tellers", timeout=1)
                return self
            except httpx.HTTPError:
                time.sleep(0.1)
        self.__exit__()
        raise RuntimeError("farm kwam niet op binnen 30 s")

    def __exit__(self, *_: object) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stderr.close()


def meet_schaal(
    count: int,
    *,
    vragen: tuple[str, ...] = VRAGEN,
    herhalingen: int = 3,
    gelijktijdig: int = 16,
    timeout_s: float = 1.0,
    seed: int = 1,
    mix: str | None = None,
    faults: dict[str, Any] | None = None,
    zoeker: Zoeker = referentie_zoeker,
) -> dict[str, Any]:
    """Meet één schaal tegen een verse farm. Alle getallen in het resultaat zijn gemeten of geteld."""
    # de farm laat een hangende bron langer wachten dan de aanroeper wacht, zodat het echt een time-out is
    faults = {"timeout_s": timeout_s * 3} | (faults or {})
    with Farm(count, seed, mix, faults) as farm:
        catalogus = httpx.get(farm.base + "/_farm", timeout=10).json()
        bronnen, apikey = catalogus["indexers"], catalogus["apikey"]
        verzoek_ms: list[float] = []
        vraag_ms: list[float] = []
        statussen: Counter[str] = Counter()
        ontvangen = 0

        def een(bron: dict[str, Any], vraag: str) -> tuple[str, int, float]:
            t0 = time.perf_counter()
            status, n = zoeker(client, farm.base, bron, vraag, apikey)
            return status, n, (time.perf_counter() - t0) * 1000

        grenzen = httpx.Limits(max_connections=gelijktijdig, max_keepalive_connections=gelijktijdig)
        was_actief = tracemalloc.is_tracing()
        if not was_actief:
            tracemalloc.start()
        tracemalloc.reset_peak()
        basis_heap = tracemalloc.get_traced_memory()[0]
        with httpx.Client(timeout=timeout_s, limits=grenzen) as client, ThreadPoolExecutor(gelijktijdig) as pool:
            start = time.perf_counter()
            for vraag in vragen * herhalingen:
                t0 = time.perf_counter()
                for status, n, ms in pool.map(lambda b, v=vraag: een(b, v), bronnen):
                    statussen[status] += 1
                    ontvangen += n
                    verzoek_ms.append(ms)
                vraag_ms.append((time.perf_counter() - t0) * 1000)
            duur = time.perf_counter() - start
        piek_heap = tracemalloc.get_traced_memory()[1] - basis_heap
        if not was_actief:
            tracemalloc.stop()
        farm_tellers = httpx.get(farm.base + "/_farm/tellers", timeout=10).json()
        piek_farm = _vm_hwm_mib(farm.proc.pid)
    gedrag = Counter(b["gedrag"] for b in bronnen)
    return {
        "indexers": count,
        "bronnen_per_vraag": len(bronnen),
        "zoekvragen": len(vraag_ms),
        "gelijktijdig": gelijktijdig,
        "timeout_s": timeout_s,
        "gedrag": dict(sorted(gedrag.items())),
        "uitgaande_verzoeken": len(verzoek_ms),
        "ontvangen_door_farm": farm_tellers["totaal"],
        "farm_per_status": farm_tellers["per_status"],
        "statussen": dict(sorted(statussen.items())),
        "ontvangen_mib": round(ontvangen / 1048576, 2),
        "duur_s": round(duur, 3),
        "doorvoer_verzoeken_per_s": round(len(verzoek_ms) / duur, 1) if duur else None,
        "verzoek_p50_ms": round(percentiel(verzoek_ms, 50), 1),
        "verzoek_p95_ms": round(percentiel(verzoek_ms, 95), 1),
        "vraag_p50_ms": round(percentiel(vraag_ms, 50), 1),
        "vraag_p95_ms": round(percentiel(vraag_ms, 95), 1),
        "piek_heap_proef_mib": round(piek_heap / 1048576, 2),
        "piek_rss_farm_mib": piek_farm,
    }


def rapport_md(uitkomst: dict[str, Any]) -> str:
    kop = (
        "| Indexers | Bronnen/vraag | Verzoeken (uit / farm) | Verzoek p50 / p95 ms | Zoekvraag p50 / p95 ms | "
        "Doorvoer /s | Heap proef MiB | RSS farm MiB | Streef p95 s / MiB (A §15.1) |\n" + "|---" * 9 + "|\n"
    )
    rijen = "".join(
        f"| {m['indexers']} | {m['bronnen_per_vraag']} | {m['uitgaande_verzoeken']} / {m['ontvangen_door_farm']} | "
        f"{m['verzoek_p50_ms']} / {m['verzoek_p95_ms']} | {m['vraag_p50_ms']} / {m['vraag_p95_ms']} | "
        f"{m['doorvoer_verzoeken_per_s']} | {m['piek_heap_proef_mib']} | {m['piek_rss_farm_mib']} | "
        f"{' / '.join(map(str, STREEF[m['indexers']])) if m['indexers'] in STREEF else '-'} |\n"
        for m in uitkomst["metingen"]
    )
    statussen = "".join(f"- {m['indexers']} indexers: {m['statussen']}\n" for m in uitkomst["metingen"])
    return (
        "# Prestatieproef indexer-engine: meting tegen de MOCK-farm\n\n"
        f"**Status: Bezig.** Gemeten op {uitkomst['gemeten_op']} met {uitkomst['zoeker']}; "
        f"Python {uitkomst['python']}, {uitkomst['platform']}, {uitkomst['cpus']} cpu's.\n\n"
        "Alle waarden zijn gemeten in deze run. De laatste kolom is de streefwaarde uit het ontwerp en geen meting.\n\n"
        f"{kop}{rijen}\nStatus per klasse (aantal verzoeken):\n\n{statussen}\n"
        "## NIET GEVALIDEERD\n\n"
        "- Met de referentie-zoeker is dit een nulmeting van simulator en kale ophaalroute over **alle** bronnen, "
        "niet van de engine (geen selectie, limiter of stroomonderbreker). De zoekvraagtijden zijn daardoor niet "
        "vergelijkbaar met de streefwaarde, die uitgaat van hooguit 16 bronnen per vraag.\n"
        "- Heap proef is de Python-heap van het proefproces; RSS farm is die van de simulator. Het geheugen van de "
        "MSO-worker en de databasegrootte zijn niet gemeten.\n"
        "- Loopback op één machine; niets tegen een echte indexer, NAS of account.\n"
    )


def main() -> int:
    p = argparse.ArgumentParser(description="Schaalbaarheidsharnas tegen de MOCK-indexerfarm")
    p.add_argument("--schalen", default=",".join(map(str, SCHALEN)))
    p.add_argument("--herhalingen", type=int, default=3)
    p.add_argument("--gelijktijdig", type=int, default=16)
    p.add_argument("--timeout", type=float, default=1.0)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--mix", default=None, help="gedragsmix voor de farm (standaard die van de farm)")
    p.add_argument("--uit", type=Path, default=REPO / "docs" / "test-evidence")
    a = p.parse_args()
    metingen = []
    for n in (int(s) for s in a.schalen.split(",")):
        m = meet_schaal(
            n, herhalingen=a.herhalingen, gelijktijdig=a.gelijktijdig, timeout_s=a.timeout, seed=a.seed, mix=a.mix
        )
        metingen.append(m)
        print(json.dumps(m), flush=True)
        if m["uitgaande_verzoeken"] != m["ontvangen_door_farm"]:
            print(f"LET OP: telling aanroeper en farm verschilt bij {n} indexers", file=sys.stderr)
    uitkomst = {
        "mock": True,
        "gemeten_op": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "zoeker": "referentie-uitwaaiering (niet de engine)",
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.machine()}",
        "cpus": os.cpu_count(),
        "metingen": metingen,
    }
    a.uit.mkdir(parents=True, exist_ok=True)
    (a.uit / "ie-prestatie.json").write_text(json.dumps(uitkomst, indent=1) + "\n", encoding="utf-8")
    (a.uit / "ie-prestatie.md").write_text(rapport_md(uitkomst), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
