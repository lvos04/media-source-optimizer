# Prestatieproef indexer-engine: meting tegen de MOCK-farm

**Status: Bezig.** Gemeten op 2026-12-09T12:02:54Z met referentie-uitwaaiering (niet de engine); Python 3.12.16, Linux x86_64, 22 cpu's.

Alle waarden zijn gemeten in deze run. De laatste kolom is de streefwaarde uit het ontwerp en geen meting.

| Indexers | Bronnen/vraag | Verzoeken (uit / farm) | Verzoek p50 / p95 ms | Zoekvraag p50 / p95 ms | Doorvoer /s | Heap proef MiB | RSS farm MiB | Streef p95 s / MiB (A §15.1) |
|---|---|---|---|---|---|---|---|---|
| 10 | 10 | 60 / 60 | 7.8 / 253.2 | 258.3 / 262.0 | 38.6 | 0.65 | 52.0 | 5 / 50 |
| 50 | 50 | 300 / 300 | 17.7 / 268.3 | 1026.3 / 1063.8 | 48.4 | 1.84 | 54.4 | 6 / 80 |
| 100 | 100 | 600 / 600 | 20.3 / 273.8 | 1152.2 / 1223.2 | 85.4 | 16.37 | 69.0 | 6 / 100 |
| 250 | 250 | 1500 / 1500 | 10.7 / 301.8 | 1643.9 / 1758.0 | 150.2 | 22.25 | 77.2 | 7 / 150 |
| 500 | 500 | 3000 / 3000 | 8.4 / 297.7 | 2626.4 / 3117.5 | 184.1 | 28.03 | 82.7 | 8 / 200 |

Status per klasse (aantal verzoeken):

- 10 indexers: {'empty': 12, 'error': 2, 'ok': 43, 'rate_limited': 3}
- 50 indexers: {'empty': 52, 'error': 12, 'ok': 216, 'quota_exhausted': 2, 'rate_limited': 6, 'timeout': 12}
- 100 indexers: {'empty': 100, 'error': 24, 'ok': 436, 'parse_error': 6, 'quota_exhausted': 4, 'rate_limited': 12, 'timeout': 18}
- 250 indexers: {'empty': 270, 'error': 60, 'ok': 1070, 'parse_error': 12, 'quota_exhausted': 10, 'rate_limited': 30, 'timeout': 48}
- 500 indexers: {'empty': 531, 'error': 120, 'ok': 2149, 'parse_error': 30, 'quota_exhausted': 20, 'rate_limited': 60, 'timeout': 90}

## NIET GEVALIDEERD

- Met de referentie-zoeker is dit een nulmeting van simulator en kale ophaalroute over **alle** bronnen, niet van de engine (geen selectie, limiter of stroomonderbreker). De zoekvraagtijden zijn daardoor niet vergelijkbaar met de streefwaarde, die uitgaat van hooguit 16 bronnen per vraag.
- Heap proef is de Python-heap van het proefproces; RSS farm is die van de simulator. Het geheugen van de MSO-worker en de databasegrootte zijn niet gemeten.
- Loopback op één machine; niets tegen een echte indexer, NAS of account.
