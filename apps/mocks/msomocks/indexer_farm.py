"""MOCK/FIXTURE: simulator voor N indexers met instelbaar gedrag (spoor S8-2, A §15.3; nooit productie).

Eén app levert ``count`` indexers (bedoeld voor 10, 50, 100, 250 en 500) onder ``/idx/<n>/...``. De soort wisselt
per nummer: Newznab, Torznab, RSS, JSON en HTML (de HTML-indexer hoort bij een Cardigann-achtige definitie op
``/idx/<n>/definition.yml``). Alles is deterministisch: releases en gedrag volgen uit ``seed`` en het nummer, een
storende bron faalt op vaste verzoeknummers. Alleen ``pubDate`` volgt de klok (zoals de bestaande Newznab-mock).

``create_app(count, seed, mix, apikey, traag_s, timeout_s, storend_elke, quota, retry_after, groot_items)``;
``mix`` is ``gedrag=gewicht,...`` over ``GEDRAG``:

- ``ok``; ``traag`` (wacht ``traag_s``); ``timeout`` (wacht ``timeout_s``); ``storend`` (elk ``storend_elke``-de
  verzoek 503); ``ratelimit`` (elk tweede verzoek 429 met ``Retry-After``); ``quota`` (na ``quota`` verzoeken 429
  met ``Retry-After: 86400``); ``fout500``; ``misvormd`` (afgebroken antwoord); ``groot`` (``groot_items`` items).

``app.state.gedrag[n]`` is tijdens een test aan te passen. ``GET /_farm`` geeft de catalogus, ``GET /_farm/tellers``
het aantal ontvangen verzoeken per indexer en per HTTP-status. Starten:
``python -m msomocks.indexer_farm --port N --count 100 [--seed 1] [--mix ok=90,traag=10] [--fault sleutel=waarde]``.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import random
import threading
from collections import Counter
from typing import Any

from fastapi import FastAPI, Request, Response

from msomocks import indexer_vectors as vec
from msomocks import newznab as nz

SCHALEN = (10, 50, 100, 250, 500)
SOORTEN = ("newznab", "torznab", "rss", "json", "html")
ZOEKPAD = {"newznab": "api", "torznab": "api", "rss": "rss", "json": "json", "html": "html"}
GEDRAG = ("ok", "traag", "storend", "ratelimit", "quota", "timeout", "fout500", "misvormd", "groot")
STANDAARD_MIX = "ok=70,traag=8,storend=6,ratelimit=4,quota=4,timeout=3,fout500=2,misvormd=1,groot=2"


def verdeel(count: int, mix: str = STANDAARD_MIX, seed: int = 1) -> list[str]:
    """Gedrag per indexer (index 0 = indexer 1): gewichten naar aantallen (grootste rest), daarna vast geschud."""
    gewichten = {k: float(v) for k, v in (deel.split("=", 1) for deel in mix.split(",") if deel)}
    onbekend = set(gewichten) - set(GEDRAG)
    totaal = sum(gewichten.values())
    if onbekend or totaal <= 0 or min(gewichten.values()) < 0:
        raise ValueError(f"ongeldige mix {mix!r}; kies uit {', '.join(GEDRAG)}")
    exact = {k: count * w / totaal for k, w in gewichten.items()}
    aantal = {k: int(x) for k, x in exact.items()}
    for k in sorted(exact, key=lambda k: exact[k] - aantal[k], reverse=True)[: count - sum(aantal.values())]:
        aantal[k] += 1
    lijst = [k for k in gewichten for _ in range(aantal[k])]
    random.Random(seed).shuffle(lijst)
    return lijst


def releases(nummer: int, seed: int, groot_items: int = 0) -> list[dict[str, Any]]:
    """Vaste releases van één indexer: een deel van de fixtures van de Newznab-mock, met eigen id en grootte."""
    rng = random.Random(f"{seed}:{nummer}")
    gekozen = rng.sample(nz.FIXTURES, rng.randint(3, len(nz.FIXTURES)))
    if groot_items:
        gekozen = [gekozen[j % len(gekozen)] for j in range(groot_items)]
    return [
        f
        | {
            "id": f"idx{nummer}-{f['id']}-{j}",
            "size": f["size"] + rng.randrange(1_000_000),
            "seeders": rng.randint(0, 400),
        }
        for j, f in enumerate(gekozen)
    ]


def create_app(
    count: int | str = 50,
    seed: int | str = 1,
    mix: str = STANDAARD_MIX,
    apikey: str = "farm-key",
    traag_s: float | str = 0.25,
    timeout_s: float | str = 5.0,
    storend_elke: int | str = 3,
    quota: int | str = 5,
    retry_after: int | str = 2,
    groot_items: int | str = 2000,
) -> FastAPI:
    count, seed = int(count), int(seed)
    app = FastAPI(title=f"mock indexerfarm ({count} indexers)")
    app.state.gedrag = dict(enumerate(verdeel(count, mix, seed), 1))
    app.state.verzoeken = Counter()  # nummer -> aantal ontvangen verzoeken
    app.state.statussen = Counter()  # HTTP-status -> aantal
    slot = threading.Lock()
    cache: dict[tuple[int, bool], list[dict[str, Any]]] = {}

    def soort_van(n: int) -> str:
        return SOORTEN[(n - 1) % len(SOORTEN)]

    def items_van(n: int) -> list[dict[str, Any]]:
        groot = app.state.gedrag[n] == "groot"
        if (n, groot) not in cache:
            cache[n, groot] = releases(n, seed, int(groot_items) if groot else 0)
        return cache[n, groot]

    def zoek(n: int, p: dict[str, str], func: str = "search") -> list[dict[str, Any]]:
        def num(k: str) -> int | None:
            return int(p[k]) if p.get(k, "").isdigit() else None

        cats = [int(c) for c in p.get("cat", "").split(",") if c.isdigit()]
        return [
            f
            for f in items_van(n)
            if nz.match(
                f,
                q=p.get("q"),
                cats=cats,
                season=num("season"),
                ep=num("ep"),
                tvdbid=num("tvdbid"),
                imdbid=p.get("imdbid"),
                tmdbid=num("tmdbid"),
                func=func,
            )
        ]

    def bestand(n: int, fid: str | None, torrent: bool) -> Response:
        f = next((x for x in items_van(n) if x["id"] == fid), None)
        if f is None:
            return Response("onbekend item", status_code=404)
        if torrent:
            return Response(nz.torrent_bytes(f["id"], f["title"]), media_type="application/x-bittorrent")
        return Response(nz.nzb_bytes(f["id"], f["title"]), media_type="application/x-nzb")

    def antwoord(n: int, wat: str, request: Request) -> Response:
        soort, p = soort_van(n), dict(request.query_params)
        base = f"{str(request.base_url).rstrip('/')}/idx/{n}"
        protocol = "usenet" if soort == "newznab" else "torrent"
        if wat == "get":
            return bestand(n, p.get("id"), protocol == "torrent")
        if wat != ZOEKPAD[soort]:
            return Response("onbekend pad", status_code=404)
        if soort in ("newznab", "torznab"):
            t = p.get("t", "")
            if t == "caps":
                return Response(nz.caps_xml(protocol=protocol, flavor="newznab"), media_type="application/xml")
            if p.get("apikey") != apikey:
                return nz._error(100, "Incorrect user credentials")
            if t == "get":
                return bestand(n, p.get("id"), protocol == "torrent")
            gevonden = zoek(n, p, t)
            body = nz.rss_xml(gevonden, protocol=protocol, base=base, apikey=apikey, offset=0, total=len(gevonden))
            return Response(body, media_type="application/xml")
        if soort == "rss":
            lijst = items_van(n)
            body = nz.rss_xml(
                lijst, protocol="torrent", base=base, apikey="", offset=0, total=len(lijst), api_path="/get"
            )
            return Response(body, media_type="application/rss+xml")
        gevonden = zoek(n, {"q": p.get("q", "")})
        if soort == "json":
            rijen = [
                {
                    "title": f["title"],
                    "guid": f["id"],
                    "link": f"{base}/get?id={f['id']}",
                    "size": f["size"],
                    "seeders": f["seeders"],
                    "categories": f["cats"],
                    "infohash": nz.infohash(f["title"]),
                    "age_days": f["age_d"],
                }
                for f in gevonden
            ]
            return Response(
                json.dumps({"mock": True, "total": len(rijen), "results": rijen}), media_type="application/json"
            )
        rijen_html = "".join(
            f'<tr class="release"><td class="title"><a href="{base}/get?id={f["id"]}">'
            f"{html.escape(f['title'])}</a></td>"
            f'<td class="size">{f["size"]}</td><td class="seeders">{f["seeders"]}</td>'
            f'<td class="date">2024-01-{1 + f["age_d"] % 28:02d}</td>'
            f'<td class="cat">{"films" if f["cats"][0] < 5000 else "series"}</td></tr>'
            for f in gevonden
        )
        return Response(f"<!doctype html><html><body><table>{rijen_html}</table></body></html>", media_type="text/html")

    @app.get("/_farm")
    def catalogus() -> dict[str, Any]:
        return {
            "mock": True,
            "count": count,
            "seed": seed,
            "apikey": apikey,
            "indexers": [
                {
                    "nummer": n,
                    "soort": soort_van(n),
                    "gedrag": app.state.gedrag[n],
                    "zoekpad": f"/idx/{n}/{ZOEKPAD[soort_van(n)]}",
                }
                for n in range(1, count + 1)
            ],
        }

    @app.get("/_farm/tellers")
    def tellers() -> dict[str, Any]:
        with slot:
            return {
                "totaal": sum(app.state.verzoeken.values()),
                "per_indexer": {str(k): v for k, v in sorted(app.state.verzoeken.items())},
                "per_status": {str(k): v for k, v in sorted(app.state.statussen.items())},
            }

    @app.get("/idx/{n}/{wat:path}")
    async def idx(n: int, wat: str, request: Request) -> Response:
        if not 1 <= n <= count:
            return Response("onbekende indexer", status_code=404)
        if wat == "definition.yml" and soort_van(n) == "html":
            tekst = vec.DEFINITIE.replace(
                "https://indexer.testlab.invalid/", f"{str(request.base_url).rstrip('/')}/idx/{n}/"
            )
            return Response(tekst.replace("id: mso-testlab-html", f"id: mso-testlab-html-{n}"), media_type="text/yaml")
        with slot:
            app.state.verzoeken[n] += 1
            k = app.state.verzoeken[n]
        gedrag = app.state.gedrag[n]
        if gedrag == "traag":
            await asyncio.sleep(float(traag_s))
        elif gedrag == "timeout":
            await asyncio.sleep(float(timeout_s))
        if gedrag == "storend" and k % int(storend_elke) == 0:
            antw = Response("Service Unavailable", status_code=503)
        elif gedrag == "ratelimit" and k % 2 == 0:
            antw = Response("Request limit reached", status_code=429, headers={"Retry-After": str(retry_after)})
        elif gedrag == "quota" and k > int(quota):
            antw = Response("Daily request limit reached", status_code=429, headers={"Retry-After": "86400"})
        elif gedrag == "fout500":
            antw = Response("Internal Server Error", status_code=500)
        else:
            antw = antwoord(n, wat, request)
            if gedrag == "misvormd":
                antw = Response(antw.body[: len(antw.body) // 2], media_type=antw.media_type)
        with slot:
            app.state.statussen[antw.status_code] += 1
        return antw

    return app


def main() -> None:
    p = argparse.ArgumentParser(prog="msomocks.indexer_farm", description="MOCK: N gesimuleerde indexers")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--count", type=int, default=50)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--mix", default=STANDAARD_MIX)
    p.add_argument("--fault", action="append", default=[], help="sleutel=waarde (overig argument van create_app)")
    args = p.parse_args()
    import uvicorn

    app = create_app(count=args.count, seed=args.seed, mix=args.mix, **dict(f.split("=", 1) for f in args.fault))
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
