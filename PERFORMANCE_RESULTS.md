# Prestatieresultaten indexer-engine

**Status: Bezig.** Eén lokale meting tegen **gesimuleerde** indexers (mock-farm, `apps/mocks/msomocks/indexer_farm.py`)
op 2026-12-09. Geen echte indexer, geen TrueNAS, geen echte schijf. Ruw bewijs:
`docs/test-evidence/ie-prestatie.{json,md}`.

## 1. Wat er gemeten is — en wat niet

- **Gemeten:** de simulator en de kale ophaalroute met een *referentie-uitwaaiering* die bij elke zoekvraag **alle**
  bronnen bevraagt, over loopback op één machine.
- **Niet gemeten:** de engine zelf. Selectie van de beste bronnen (`orchestrator.max_sources`, standaard 16), de
  limiter, de stroomonderbreker, de cache, de database en de worker zitten niet in deze meting.

De zoekvraagtijden hieronder zijn daardoor een bovengrens voor "alles bevragen", geen voorspelling van de engine.
Ze zijn **niet vergelijkbaar** met de streefwaarden uit `INDEXER_ENGINE_ARCHITECTURE.md` §15.1, die uitgaan van
hooguit 16 bronnen per zoekvraag.

## 2. Opzet

| | |
|---|---|
| Commando | `nice -n 19 python tests/stack/ie_prestatie.py` met de schalen 10, 50, 100, 250, 500 en `--herhalingen 1` |
| Omgeving | ontwikkelmachine, Python 3.12, Linux x86_64, 22 cpu's; farm en proef op dezelfde machine |
| Duur | 51 s wandklok, 22,8 s gebruikers-CPU |
| Gedrag van de farm | gemengd: gewoon, leeg, traag, fout, quotum op, begrensd, onleesbaar antwoord |
| Herhalingen | 1 per schaal: geen spreiding tussen runs bekend |

## 3. Resultaten (gesimuleerd)

| Indexers | Verzoeken | Verzoek p50 / p95 (ms) | Zoekvraag p50 / p95 (ms) | Doorvoer (/s) | Heap proef (MiB) | RSS farm (MiB) | Ontvangen (MiB) |
|---|---|---|---|---|---|---|---|
| 10 | 60 | 7,8 / 253,2 | 258,3 / 262,0 | 38,6 | 0,65 | 52,0 | 0,13 |
| 50 | 300 | 17,7 / 268,3 | 1026,3 / 1063,8 | 48,4 | 1,84 | 54,4 | 1,63 |
| 100 | 600 | 20,3 / 273,8 | 1152,2 / 1223,2 | 85,4 | 16,37 | 69,0 | 6,92 |
| 250 | 1500 | 10,7 / 301,8 | 1643,9 / 1758,0 | 150,2 | 22,25 | 77,2 | 26,31 |
| 500 | 3000 | 8,4 / 297,7 | 2626,4 / 3117,5 | 184,1 | 28,03 | 82,7 | 70,72 |

Antwoordsoorten bij 500 indexers (3000 verzoeken): 2149 goed, 531 leeg, 120 fout, 90 tijdsoverschrijding,
60 begrensd, 30 onleesbaar, 20 quotum op.

"Heap proef" is de Python-heap van het proefproces, "RSS farm" het geheugen van de simulator. Geen van beide is het
geheugen van de MSO-worker.

## 4. Knelpunten

1. **De traagste bron bepaalt de zoekvraag.** Het p95 per verzoek blijft rond 250–300 ms (de trage bronnen van de
   farm), terwijl het p50 onder 21 ms ligt. Bij "alles bevragen" wacht elke zoekvraag op die staart. Dit is waarom
   de engine een tijdsgrens per bron en een selectie nodig heeft.
2. **Uitwaaiering over alle bronnen schaalt niet.** De zoekvraag gaat van 0,26 s (10) naar 3,1 s p95 (500). Het
   ontwerp vangt dit met hooguit 16 bronnen per zoekvraag; dat pad is hier niet gemeten.
3. **Ontvangen volume groeit sneller dan het aantal bronnen** (0,13 → 70,72 MiB): grote antwoorden tellen op.
   `search.per_source_limit` en de leesgrenzen van de ophaallaag begrenzen dit in de engine.
4. **Geheugen van de proef blijft klein** (28 MiB heap bij 500), maar zegt niets over de worker.

## 5. Aanbevolen TrueNAS-instellingen

Dit zijn **afgeleide adviezen, niet gemeten op TrueNAS**. Ze volgen uit de standaardwaarden van de installatie
(`deploy/truenas/compose.yaml`) en uit de meting hierboven.

| Aantal eigen indexers | Advies |
|---|---|
| tot ongeveer 100 | de standaardlimieten laten staan (API en worker elk 2 cpu's en 768 MiB; database 2 cpu's en 1 GiB) |
| 100 tot 500 | eerst meten op de eigen installatie; pas daarna zo nodig `MSO_WORKER_MEM` en `MSO_PG_MEM` verhogen. Er is geen gemeten waarde die een bepaald getal rechtvaardigt |

Verder:

- Laat `orchestrator.max_sources` op 16 (maximum 32). Hoger maakt elke zoekvraag trager (knelpunt 1 en 2).
- Verhoog `search.timeout_s` niet om trage bronnen te redden; laat het onderhoud trage bronnen ontzien.
- Bij meer dan 100 indexers: laat de meeste in de stand `ontdekt` of `uit` en activeer alleen wat goed scoort.

## NIET GEVALIDEERD

- Geen meting van de engine, de worker, de database of de image; alleen simulator en ophaalroute.
- Geen echte indexer, geen internet, geen TrueNAS, geen HDD/SSD-pool, geen ARC- of datasetinstellingen.
- Eén herhaling per schaal; geen duurproef; geen meting onder gelijktijdige gebruikers.
- Databasegrootte en groei van de meettabellen bij 500 indexers zijn niet gemeten.
- De adviezen in §5 zijn redenering, geen meetresultaat.
