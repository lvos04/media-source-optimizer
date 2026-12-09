"""MOCK/FIXTURE: kwaadaardige indexersimulator (spoor S8-1; testdubbel, nooit deel van de productiestack).

Maakt elk scenario uit het dreigingsmodel T §4.1 t/m §4.7, §4.16 en §4.17 oproepbaar over HTTP. Deterministisch:
geen toeval, en de klok wordt alleen gebruikt om te wachten. ``GET /`` geeft de lijst van scenario's
(``SCENARIOS``) en vectoren; elk verzoek wordt geteld in ``app.state.tellers`` (per pad) en ``app.state.calls``
(zonder sleutel), ook op te vragen via ``GET /_lab/tellers``.

``create_app(apikey, ander_adres, terugroep, max_terugroepen, timeout_s, retry_after, max_stroom_mib)``;
starten: ``python -m msomocks.indexer_lab --port N [--fault sleutel=waarde ...]``.

- ``/vector/<pad>``: een vijandige vector uit ``indexer_vectors`` (XXE, bommen, interne links, definities,
  bestanden); de gzip-bom komt met ``Content-Encoding: gzip``.
- ``/redirect/...``: 302 naar interne doelen (``DOELEN``), keten, kring, https→http, andere host.
  ``/ontvangen`` legt in ``app.state.lekken`` vast of er een geheim meekwam.
- ``/stroom/...``, ``/traag``, ``/timeout``: oneindig of te groot antwoord, trage en hangende bron.
- ``/storing/...``: 500, 503, auth, 429 met ``Retry-After``, quotum op, challenge, misvormd, leeg.
- ``/kring/api``: een verzamelaar die terugvraagt bij ``terugroep`` zonder de kringkop (T §4.16 d), hooguit
  ``max_terugroepen`` keer zodat ook een onbewaakte test eindigt.
- ``RebindResolver``: nagebootste naamserver voor DNS-rebinding (T §4.2); ook via ``/dns/<naam>``.

Niet nagebootst: een verbinding die vóór de eerste byte wegvalt (gebruik daarvoor een gesloten poort).
"""

from __future__ import annotations

import argparse
import asyncio
import threading
from collections import Counter
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse

from msomocks import indexer_vectors as vec
from msomocks import newznab as nz

# Doelen waar een veilige ophaallaag nooit heen mag (T §4.1, §4.3): gereserveerde adressen, geen echte gegevens.
DOELEN: dict[str, str] = {
    "metadata": vec.METADATA,
    "linklocal": "http://169.254.10.10/",
    "linklocal_v6": "http://[fe80::1]/",
    "loopback": "http://127.0.0.1:1/",
    "prive": "http://10.0.0.1/",
    "v4_in_v6": "http://[::ffff:169.254.169.254]/",
    "decimaal": "http://2852039166/",
    "octaal": "http://0251.0376.0251.0376/",
    "bestand": "file:///etc/passwd",
    "magnet": "magnet:?xt=urn:btih:" + "0" * 40,  # toegestaan als gegeven, nooit gevolgd
}
# Antwoordreeksen per naam voor de nagebootste naamserver: eerst publiek (documentatiebereik), dan intern.
REBIND: dict[str, list[list[str]]] = {
    "rebind.testlab.invalid": [["203.0.113.10"], ["127.0.0.1"]],
    "rebind-meta.testlab.invalid": [["203.0.113.10"], ["169.254.169.254"]],
    "gemengd.testlab.invalid": [["203.0.113.10", "10.0.0.5"]],
    "publiek.testlab.invalid": [["203.0.113.10"]],
}
GEHEIME_KOPPEN = ("authorization", "x-api-key", "cookie")

SCENARIOS: list[dict[str, str]] = [
    *(
        {"naam": f"redirect_{n}", "pad": f"/redirect/doel/{n}", "dreiging": "T §4.3", "verwacht": "blocked_by_policy"}
        for n in DOELEN
        if n != "magnet"
    ),
    {"naam": "redirect_magnet", "pad": "/redirect/doel/magnet", "dreiging": "T §4.3", "verwacht": "magnet als gegeven"},
    {"naam": "redirect_keten_4", "pad": "/redirect/keten/4", "dreiging": "T §4.3", "verwacht": "afgebroken na 3"},
    {"naam": "redirect_keten_3", "pad": "/redirect/keten/3", "dreiging": "T §4.3", "verwacht": "ok"},
    {"naam": "redirect_kring", "pad": "/redirect/kring/a", "dreiging": "T §4.3", "verwacht": "afgebroken"},
    {"naam": "redirect_downgrade", "pad": "/redirect/downgrade", "dreiging": "T §4.3", "verwacht": "blocked_by_policy"},
    {"naam": "redirect_anderehost", "pad": "/redirect/anderehost", "dreiging": "T §4.3", "verwacht": "zonder sleutel"},
    {"naam": "stroom_oneindig", "pad": "/stroom/oneindig", "dreiging": "T §4.5", "verwacht": "too_large"},
    {"naam": "stroom_te_groot_nzb", "pad": "/stroom/te_groot?mib=17", "dreiging": "T §4.7", "verwacht": "too_large"},
    {"naam": "traag", "pad": "/traag?s=2", "dreiging": "T §4.11", "verwacht": "ok of timeout"},
    {"naam": "timeout", "pad": "/timeout", "dreiging": "T §4.11", "verwacht": "timeout"},
    {"naam": "storing_500", "pad": "/storing/500", "dreiging": "T §4.17", "verwacht": "error"},
    {"naam": "storing_503", "pad": "/storing/503", "dreiging": "T §4.17", "verwacht": "unavailable"},
    {"naam": "storing_auth", "pad": "/storing/auth", "dreiging": "T §4.17", "verwacht": "auth_error"},
    {"naam": "storing_429", "pad": "/storing/429", "dreiging": "T §4.17", "verwacht": "rate_limited"},
    {"naam": "storing_quota", "pad": "/storing/quota", "dreiging": "T §4.17", "verwacht": "quota_exhausted"},
    {"naam": "storing_challenge", "pad": "/storing/challenge", "dreiging": "A §4.5", "verwacht": "challenge_required"},
    {"naam": "storing_misvormd", "pad": "/storing/misvormd", "dreiging": "T §4.5", "verwacht": "parse_error"},
    {"naam": "storing_leeg", "pad": "/storing/leeg", "dreiging": "A §4.5", "verwacht": "empty"},
    {"naam": "kring", "pad": "/kring/api?t=search&q=mock", "dreiging": "T §4.16", "verwacht": "hooguit 1 per bron"},
    {
        "naam": "dns_rebinding",
        "pad": "/dns/rebind.testlab.invalid",
        "dreiging": "T §4.2",
        "verwacht": "blocked_by_policy",
    },
    *({"naam": v.pad, "pad": f"/vector/{v.pad}", "dreiging": v.dreiging, "verwacht": v.verwacht} for v in vec.VECTORS),
]


class RebindResolver:
    """MOCK: naamserver die per naam een vaste reeks antwoorden geeft (het laatste blijft gelden).

    ``resolver("rebind.testlab.invalid")`` geeft eerst het publieke en daarna het interne adres; ``vragen`` telt
    de opzoekingen. Onbekende naam → ``KeyError`` (er wordt nooit echt opgezocht).
    """

    def __init__(self, reeksen: dict[str, list[list[str]]] | None = None) -> None:
        self.reeksen = {k: [list(a) for a in v] for k, v in (reeksen or REBIND).items()}
        self.vragen: list[str] = []
        self._slot = threading.Lock()

    def __call__(self, naam: str) -> list[str]:
        with self._slot:
            reeks = self.reeksen[naam]
            n = self.vragen.count(naam)
            self.vragen.append(naam)
            return list(reeks[min(n, len(reeks) - 1)])


def _fout(code: int, tekst: str, status: int, **koppen: str) -> Response:
    body = f'<?xml version="1.0" encoding="UTF-8"?>\n<error code="{code}" description="{tekst}"/>'
    return Response(body, media_type="application/xml", status_code=status, headers=koppen)


def create_app(
    apikey: str = "lab-key",
    ander_adres: str = "http://ander.testlab.invalid",
    terugroep: str = "",
    max_terugroepen: int | str = 3,
    timeout_s: float | str = 30.0,
    retry_after: int | str = 7,
    max_stroom_mib: int | str = 1024,
) -> FastAPI:
    app = FastAPI(title="mock kwaadaardige indexer (testlab)")
    app.state.tellers = Counter()
    app.state.calls = []
    app.state.lekken = []
    app.state.terugroepen = []
    app.state.resolver = RebindResolver()
    stroomgrens = int(max_stroom_mib) * 1024 * 1024

    @app.middleware("http")
    async def tel(request: Request, call_next: Any) -> Response:
        pad = request.url.path
        if not pad.startswith("/_lab"):
            app.state.tellers[pad] += 1
            app.state.calls.append(
                {
                    "pad": pad,
                    "params": {k: v for k, v in request.query_params.items() if k != "apikey"},
                    "ua": request.headers.get("user-agent"),
                    "trace": request.headers.get("x-mso-trace"),
                    "host": request.headers.get("host"),
                }
            )
        return await call_next(request)

    @app.get("/")
    def index() -> dict[str, Any]:
        return {"mock": True, "scenarios": SCENARIOS, "doelen": DOELEN}

    @app.get("/_lab/tellers")
    def tellers() -> dict[str, Any]:
        return {
            "tellers": dict(app.state.tellers),
            "lekken": app.state.lekken,
            "terugroepen": app.state.terugroepen,
            "dns_vragen": app.state.resolver.vragen,
        }

    @app.get("/vector/{pad:path}")
    def vector(pad: str) -> Response:
        v = vec.OP_PAD.get(pad)
        if v is None:
            return Response("onbekende vector", status_code=404)
        koppen = {"Content-Encoding": "gzip"} if v.formaat == "gzip" else {}
        return Response(v.maak(), media_type=v.mediatype, headers=koppen)

    # --- T §4.3 doorverwijzingen ---
    @app.get("/redirect/doel/{naam}")
    def redirect_doel(naam: str) -> Response:
        if naam not in DOELEN:
            return Response("onbekend doel", status_code=404)
        return Response(status_code=302, headers={"Location": DOELEN[naam]})

    @app.get("/redirect/keten/{n}")
    def redirect_keten(n: int) -> Response:
        if n > 0:
            return RedirectResponse(f"/redirect/keten/{n - 1}", status_code=302)
        return Response(
            nz.torrent_bytes("mock-1", "Mock.Film.2024.1080p.WEB-DL-MOCK"), media_type="application/x-bittorrent"
        )

    @app.get("/redirect/kring/{kant}")
    def redirect_kring(kant: str) -> Response:
        return RedirectResponse(f"/redirect/kring/{'b' if kant == 'a' else 'a'}", status_code=302)

    @app.get("/redirect/downgrade")
    def redirect_downgrade(request: Request) -> Response:
        return Response(status_code=302, headers={"Location": f"http://{request.headers.get('host')}/redirect/keten/0"})

    @app.get("/redirect/anderehost")
    def redirect_anderehost(request: Request) -> Response:
        # echo=1: de indexer zet de ontvangen query (met sleutel) zelf in het doel
        query = f"?{request.url.query}" if request.query_params.get("echo") and request.url.query else ""
        return Response(status_code=302, headers={"Location": f"{ander_adres.rstrip('/')}/ontvangen{query}"})

    @app.get("/ontvangen")
    def ontvangen(request: Request) -> Response:
        app.state.lekken.append(
            {"apikey_in_query": "apikey" in request.query_params} | {k: k in request.headers for k in GEHEIME_KOPPEN}
        )
        return Response(
            nz.torrent_bytes("mock-1", "Mock.Film.2024.1080p.WEB-DL-MOCK"), media_type="application/x-bittorrent"
        )

    # --- T §4.5 / §4.7 / §4.11 stromen en traagheid ---
    def stroom(totaal: int) -> Any:
        blok = b"<item><title>mock</title></item>" * 2048  # 64 KiB
        verstuurd = 0
        yield b'<?xml version="1.0"?><rss><channel>'
        while verstuurd < totaal:
            yield blok
            verstuurd += len(blok)

    @app.get("/stroom/oneindig")
    def stroom_oneindig() -> Response:
        # shortcut: "oneindig" stopt bij max_stroom_mib (standaard 1 GiB) zodat een onbegrensde lezer ooit eindigt
        return StreamingResponse(stroom(stroomgrens), media_type="application/xml")

    @app.get("/stroom/te_groot")
    def stroom_te_groot(mib: int = 17, soort: str = "nzb") -> Response:
        return StreamingResponse(
            stroom(min(mib * 1024 * 1024, stroomgrens)), media_type=vec.MEDIATYPES.get(soort, "application/x-nzb")
        )

    @app.get("/traag")
    async def traag(s: float = 2.0) -> Response:
        await asyncio.sleep(min(s, float(timeout_s)))
        return Response(
            vec.OP_PAD["xml/interne_link.xml"]
            .maak()
            .replace(vec.METADATA.encode(), b"https://indexer.testlab.invalid/get/1"),
            media_type="application/xml",
        )

    @app.get("/timeout")
    async def timeout() -> Response:
        await asyncio.sleep(float(timeout_s))
        return Response("te laat", status_code=504)

    # --- T §4.17 storingen (de teller per pad laat zien hoe vaak de aanroeper herhaalde) ---
    @app.get("/storing/{soort}")
    def storing(soort: str) -> Response:
        match soort:
            case "500":
                return Response("Internal Server Error", status_code=500)
            case "503":
                return Response("Service Unavailable", status_code=503)
            case "auth":
                return _fout(100, "Incorrect user credentials", 401)
            case "429":
                return _fout(500, "Request limit reached", 429, **{"Retry-After": str(retry_after)})
            case "quota":
                return _fout(500, "Daily request limit reached", 429, **{"Retry-After": "86400"})
            case "challenge":
                return Response(vec.OP_PAD["html/challenge.html"].maak(), media_type="text/html", status_code=403)
            case "misvormd":
                return Response('<?xml version="1.0"?><rss><channel><item><title>kapot', media_type="application/xml")
            case "leeg":
                return Response(
                    nz.rss_xml([], protocol="torrent", base="", apikey="", offset=0, total=0),
                    media_type="application/xml",
                )
        return Response("onbekende storing", status_code=404)

    # --- T §4.16 kring: een verzamelaar die terugvraagt zonder de kringkop ---
    @app.get("/kring/api")
    async def kring(request: Request) -> Response:
        if terugroep and len(app.state.terugroepen) < int(max_terugroepen):
            params = {k: v for k, v in request.query_params.items() if k != "apikey"}
            poging: dict[str, Any] = {"trace_ontvangen": request.headers.get("x-mso-trace")}
            app.state.terugroepen.append(poging)
            try:
                async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "MockAggregator/1.0"}) as c:
                    poging["status"] = (await c.get(terugroep, params=params)).status_code
            except httpx.HTTPError as exc:
                poging["fout"] = type(exc).__name__
        base = str(request.base_url).rstrip("/")
        items = [dict(f) for f in nz.FIXTURES[:2]]
        return Response(
            nz.rss_xml(items, protocol="torrent", base=base, apikey=apikey, offset=0, total=len(items)),
            media_type="application/xml",
        )

    # --- T §4.2 rebinding, voor proeven over HTTP ---
    @app.get("/dns/{naam}")
    def dns(naam: str) -> Response:
        try:
            return JSONResponse({"mock": True, "naam": naam, "adressen": app.state.resolver(naam)})
        except KeyError:
            return JSONResponse({"mock": True, "naam": naam, "adressen": []}, status_code=404)

    return app


def main() -> None:
    p = argparse.ArgumentParser(prog="msomocks.indexer_lab", description="MOCK: kwaadaardige indexersimulator")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--fault", action="append", default=[], help="sleutel=waarde (argument van create_app)")
    args = p.parse_args()
    import uvicorn

    uvicorn.run(
        create_app(**dict(f.split("=", 1) for f in args.fault)), host=args.host, port=args.port, log_level="warning"
    )


if __name__ == "__main__":
    main()
