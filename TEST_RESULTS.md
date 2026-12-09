# Testresultaten — Media Source Optimizer (1.0.0 t/m 1.6.0)

Datum: 2 november 2026. Alles hieronder is **echt uitgevoerd** in een Linux-sandbox (4 vCPU, 15 GB RAM,
Docker 29.9, PostgreSQL 16.15) tegen mock-diensten die de publieke API's van Prowlarr, SABnzbd, qBittorrent,
MediaGuard, Newznab/Torznab, Spotweb en NNTP nabootsen. Ruwe bewijsstukken: `docs/test-evidence/`.

**Niet uitgevoerd** (geen hardware/credentials beschikbaar): installatie op echte TrueNAS SCALE, echte
Prowlarr/SABnzbd/qBittorrent/MediaGuard-instanties, echte Usenet-providers, echte trackers, CI op GitHub.
Zie [docs/HARDWARE_ACCEPTANCE.md](docs/HARDWARE_ACCEPTANCE.md).

## Samenvatting

| Suite | Resultaat | Bewijs |
|---|---|---|
| Backend unit/contract/integratie (pytest, echte PostgreSQL, mocks over echte HTTP) | **310 / 310 geslaagd**, 0 overgeslagen (219 s) | `docs/test-evidence/pytest-junit.xml` |
| Lint (ruff: core, mocks, stacktests) | 0 meldingen | — |
| Web typecheck + eslint + `next build` | 0 fouten (build via web-image) | image `media-source-optimizer-web` |
| Containerstack (gebouwde images + 7 mocks) smoke/e2e | **19 / 19 geslaagd** | `docs/test-evidence/stack-smoke-report.md` |
| Playwright (15 schermen × donker/licht × 1440/390 + toetsenbord, alleen-lezen, login) | **68 / 68 geslaagd** | `docs/test-evidence/playwright.log`, `docs/screenshots/` (60 png) |

## 0h. Prowlarr-vervanging — golf 3B ronde 2: herstel van de audit N5 (9 dec 2026)

**Status: Bezig.** Branch `feat/prowlarr-vervanging`, nog niet uitgebracht. De volledige set draait op de externe
Forgejo-CI; nummer en uitkomst van de run op de eindcommit staan in het herstelrapport van ronde 2 (dit bestand kan
zijn eigen run niet noemen). Lokaal is in deze ronde **geen** database gebruikt en niets gebouwd.

| Punt | Proef | Soort |
|---|---|---|
| B1 | `test_indexer_definitions_parser.py`: beide aanvalspatronen uit de audit geweigerd; goedgekeurde patronen op de grens van de keuring blijven onder de tijdgrens van de test | geen netwerk, geen database |
| B2, N1, N2 | `test_indexer_access_class.py`: `registry.save` → rij → `health.bind` → `ctx.fetch`; interne adressen en interne downloadlinks geweigerd zonder verzoek; K7 alleen uitdrukkelijk; `::` ook in K7 geweigerd; acht adapters te koppelen | PostgreSQL van de CI; transport is een **mock** |
| N3 | `test_indexer_definitions_updater.py` | geheugenopslag |
| N4 | `test_search_orchestrator_profiles.py`: de volgorde van het plan verandert met de hints van de echte Autopilot-klasse | geheugenopslag |
| N5 | `test_indexer_definitions_interpreter.py` | **mock**-transport |
| N6 | `test_indexer_security_sqli.py` | PostgreSQL van de CI |
| N10, N11 | `test_indexer_discovery_workflow.py` | PostgreSQL van de CI |

### Lokaal (licht, geen database, geen build)

| Commando | Slotregel | Exit |
|---|---|---|
| `ruff check apps/core apps/mocks tests/stack scripts` | `All checks passed!` | 0 |
| `python scripts/bronkopie.py controleer` | kopieën in orde | 0 |
| `pytest -q -p no:warnings` op de unit-bestanden zonder databasefixture | alle uitgevoerde tests groen, 1 xfailed | 0 |

### NIET GEVALIDEERD

- Echte TrueNAS, echte indexers, trackers, providers, Prowlarr, MediaGuard, Sonarr, Radarr, Emby: niets.
- De tests met een database (B2, N2, N6, N10, N11) zijn lokaal niet gedraaid; alleen de CI bewijst ze.
- Geen browsertest en geen scherm voor adapterkeuze, toegangsklasse of het aantal voorbeelden.
- Een adapter buiten de Newznab-familie met een inloggeheim is via het productpad niet in te richten.
- N7, N8, N9 en de vergrendeling van `StateStore` uit de audit zijn niet aangepakt.
- De tijdgrens in de regex-snelheidstest is op een ontwikkelmachine afgesteld; op een trage runner is de marge kleiner.

## 0g. Prowlarr-vervanging — golf 3A-plus: open gaten gedicht (9 dec 2026)

**Status: Bezig.** Branch `feat/prowlarr-vervanging`, nog niet uitgebracht. De volledige set draait op de externe
Forgejo-CI; het nummer en de uitkomst van de run op de eindcommit staan in het golfrapport 3A-plus (dit bestand kan
zijn eigen run niet noemen). Lokaal is alleen de kernsuite tegen een wegwerp-PostgreSQL gedraaid, zonder build.

### Wat er bij kwam

| Onderdeel | Proef | Soort |
|---|---|---|
| `search.native_engine` standaard aan | `test_search_service.py` en `test_newznab_server.py` draaien elke proef op beide paden (`engine` en `direct`); `test_release_gate.py` de HTTP-proeven; `test_indexers_direct.py` heeft een eigen proef voor limiet en quotum op de engine | **mock**: Newznab/Torznab/Spotweb-simulators over lokale HTTP |
| Back-up en herstel van de 14 tabellen 0700–0770 | `apps/core/tests/test_backup_indexer_tables.py`: alle 14 tabellen en de nieuwe kolommen van `direct_indexers` gevuld, back-up, wissen, herstel, rij voor rij gelijk | echte PostgreSQL 16 van de testomgeving; geen echte NAS |
| Meegeleverde voorbeeldcatalogus | `test_indexer_discovery_catalog.py`, `test_indexer_discovery_workflow.py` | geen netwerk: voorbeeldadressen worden nooit bevraagd |
| Keten (a) verse installatie zonder Prowlarr | `apps/core/tests/unit/test_prowlarr_replacement_e2e.py` | **mock**: indexers zijn simulators in het testproces |
| Keten (b) strategie C: feeds, herstelzoekopdracht, kringregel | idem | **mock**: Sonarr, Radarr en MediaGuard zijn een testclient met User-Agent en afnemerssleutel |
| Keten (c) overstap in 13 stappen en volledige terugval | idem | **mock**: Prowlarr is `MockProwlarr`; de back-up van stap 2 is echt (PostgreSQL) |
| Keten (d) herstart, definitie-terugval, databaseherstel | idem | **mock**-indexers; "herstart" is het opnieuw opbouwen van de runtime, geen containerherstart |

### Aangepaste bestaande proeven (met reden)

De engine wijkt op een paar punten bewust af van de directe client. Waar een bestaande proef dat raakte, is de proef
op beide paden gezet en de verwachting voor het engine-pad benoemd; geen veiligheidsproef is afgezwakt.

| Proef | Verschil op het engine-pad |
|---|---|
| status bij HTTP 500 | de engine meldt `unavailable`, de directe client `error` |
| ontdubbelen | de engine vraagt één keer per upstream-adres en voegt samen op titel plus exacte grootte; de proef gebruikt daarom een eigen simulator per bron |
| `X-MSO-Trace` | de engine stuurt de kop nooit naar een vreemde indexer; de kringregel werkt op de bron-graaf |
| limiet en quotum | eigen proef voor de engine (zoekcache, daarna `rate_limited`); de oude proef staat vast op de directe client |
| magnet-doorverwijzing | de engine eist een geldige infohash in de bewaarde release |

### Lokaal (kernsuite, wegwerp-PostgreSQL 16, geen build)

| Commando | Slotregel | Exit |
|---|---|---|
| `ruff check apps/core apps/mocks tests/stack scripts` | `All checks passed!` | 0 |
| `python scripts/bronkopie.py controleer` | kopieën in orde | 0 |
| `pytest -p no:warnings` in `apps/core` | `2 failed, 2630 passed, 3 skipped, 1 xfailed, 7 subtests passed in 544.54s`; de 2 fouten zijn `test_ci_werkbranch.py::test_release_weigert_ongepinde_checkout_voor_publicatie` en komen door de lokale omgeving (geen `python`-commando), niet door deze wijziging | 1 |
| `pytest tests/unit/test_prowlarr_replacement_e2e.py` | `4 passed` | 0 |

### NIET GEVALIDEERD

- Echte TrueNAS, echte indexers, trackers, providers, Prowlarr, MediaGuard, Sonarr, Radarr, Emby: niets.
- De ketenproeven draaien op kernniveau met simulators in het testproces. De stackproeven (`tests/stack/ie_pariteit.py`,
  `ie_overstap.py`) en de uitbreiding van de MediaGuard-contractproef met de stand `direct` bestaan niet.
- De pariteitsproef (native tegenover de Prowlarr-simulator per categorie) bestaat niet.
- De meegeleverde catalogus bevat alleen voorbeelden; ontdekking van een echte bron is niet beproefd.
- De gezondheidstest van de ontdekking en de schaduwvergelijking van de overstap gebruiken in productie nog de
  directe Newznab-client; in de ketenproeven lopen ze via de engine (ingevoegd via de bestaande haken).
- Geen browsertest doorloopt de nieuwe handelingen. Geen beveiligingsaudit; die volgt in golf 3B.

## 0f. Eigen indexer-engine en Prowlarr-vervanging — golf 3A (9 dec 2026)

**Status: Bezig.** Branch `feat/prowlarr-vervanging`, nog niet uitgebracht. Alle suites hieronder draaiden op de
externe Forgejo-CI (`ci.yaml`, volledige set); lokaal is alleen licht gecontroleerd. De oudere secties van dit
document (0e en lager) zijn ongewijzigd en beschrijven eerdere versies.

### CI-runs

| Run | Commit | Wat | Uitkomst |
|---|---|---|---|
| 78 | `784bd8f` | volledige set na de web-aansluiting en de basismetingen | **rood**: `python` 1 fout van 2567 (`test_migration_roundtrip_preserves_existing_tables`: de lijst met nieuwe tabellen miste de 14 tabellen van 0700–0770); `e2e` eerst gestrand op de pakketinstallatie van de runner (geen testuitvoer), na herstart 5 fouten van 237; `stack` overgeslagen |
| 79 | `784bd8f` | per vergissing opnieuw gestart op dezelfde commit | **rood**, zelfde oorzaak als 78; telt niet als bewijs |
| 80 | `bf249db` | herstel van de migratieproef | **rood**: alleen `e2e` (dezelfde 5 fouten); de andere acht jobs groen, `python` 2567 groen |
| 81 | `b976533` | herstel van de twee browsertests | **groen**: 9 van 9 jobs `success` |

De 5 e2e-fouten in run 78 en 80: vier keer horizontale paginascroll op 320 px met vergrote tekstafstand op de
schermen NZB-indexers en Torrent-indexers (een sectiekop met een lang samengesteld woord), en één keer de
kerncijfertest van het overzicht, die de nieuwe indexertegels meetelde. Beide hersteld in `b976533`.

Na run 81 volgde alleen nog een commit met documenten en meetbewijs; de run op die eindcommit staat in het
golfrapport, niet in dit bestand (het bestand kan zijn eigen run niet noemen).

### Suites in de groene run

Run 81 op commit `b976533`:

| Job | Wat | Uitkomst |
|---|---|---|
| `python` | ruff, bronkopieën, pytest met PostgreSQL 16 (kern, incl. 40 testbestanden van de indexer-engine in `apps/core/tests/unit/`) | `2567 passed, 3 skipped, 1 xfailed, 7 subtests passed in 758.25s` |
| `web` | Peil-controle, typen, lint, vitest, build | vitest: 12 bestanden, 222 van 222 groen (waarvan 18 in `indexerbeheer.test.tsx`) |
| `images (core)`, `images (mocks)`, `images (web)` | de drie images bouwen | success |
| `mediaguard_contract` | contractproef tegen de gepinde MediaGuard-kern 1.2.2 met nep-Radarr | "leesroutes, rollen en degradatie bevestigd" |
| `allinone` | alles-in-één-image, incl. upgrades vanaf de gepubliceerde 1.3.0-, 1.5.0- en 1.6.0-images naar schema 770 | 25 van 25 scenario's groen, 0 overgeslagen |
| `stack` | teststack met de gebouwde images en de simulators (rookproef) | 19 van 19 controles OK |
| `e2e` | Playwright tegen de teststack | `237 passed (11.7m)` |

### Wat een mock is

Elke externe dienst in deze tests is een simulator. Geen enkele test raakt een echte indexer, tracker, provider,
Prowlarr, MediaGuard-installatie, Sonarr/Radarr, Emby of NAS.

| Test of suite | Wat gesimuleerd is (**mock**) |
|---|---|
| `apps/core/tests/unit/test_indexer_adapters_*.py`, `test_indexer_engine_*.py` | indexers (Newznab, Torznab, Spotweb, RSS, JSON, XML): nagebootste antwoorden en een nep-ophaallaag |
| `test_indexer_definitions_*.py` | definities en hun bron: zelfgeschreven voorbeelden, geen definitie van derden |
| `test_indexer_discovery_*.py` | catalogus en bronnen: testcatalogus; de meegeleverde catalogus was in deze golf leeg en bevat sinds golf 3A-plus (§0g) alleen voorbeeldregels |
| `test_indexer_autopilot_*.py`, `test_indexer_scoring_*.py`, `test_indexer_costs_*.py` | metingen, prijzen en abonnementen: testgegevens in de proefdatabase |
| `test_search_orchestrator_*.py`, `test_native_wiring.py` | bronnen achter de zoekdienst en de feeds |
| `test_prowlarr_migration_*.py` | Prowlarr (inventaris, registratie) |
| `test_indexer_testlab_*.py` | kwaadaardige indexersimulator en mock-farm (`apps/mocks/msomocks/indexer_{lab,farm}.py`) |
| `tests/stack/mediaguard_contract.py` | Radarr is nep; MediaGuard is de gepinde kern-image, geen installatie |
| `apps/web/tests/unit/indexerbeheer.test.tsx` | de kern: nagebootste antwoorden in exact de vorm van de echte routes |
| jobs `stack`, `allinone`, `e2e` | Prowlarr, SABnzbd, qBittorrent, MediaGuard, Newznab/Torznab, Spotweb, NNTP: de simulators uit `apps/mocks` |
| `tests/stack/ie_prestatie.py` | 10 tot 500 gesimuleerde indexers (mock-farm); zie `PERFORMANCE_RESULTS.md` |

### Lokaal (licht, geen database, geen build)

| Commando | Slotregel | Exit |
|---|---|---|
| `ruff check apps/core apps/mocks tests/stack scripts` | `All checks passed!` | 0 |
| `python scripts/bronkopie.py controleer` | kopieën in orde | 0 |
| `nice -n 19 python tests/stack/ie_prestatie.py` (10/50/100/250/500, gesimuleerd) | rapport in `docs/test-evidence/ie-prestatie.md` | 0 |

### NIET GEVALIDEERD

- Echte TrueNAS-installatie, echte schijven, datasets en rechten: niets.
- Echte indexers, trackers, Usenet-providers, catalogusaanbieders of accounts: niets. Alle bronnen zijn mocks.
- Echte Prowlarr, MediaGuard, Sonarr, Radarr, SABnzbd, qBittorrent of Emby: niets.
- MediaGuards stand `direct` met de MSO-feeds als indexers (strategie C) is niet end-to-end beproefd.
- De Prowlarr-overstap is niet als geheel tegen de teststack doorlopen (geen `tests/stack/ie_overstap.py`), en de
  pariteitsproef en de proef "verse installatie zonder Prowlarr" bestaan niet.
- De bestaande schermproef (Playwright) opent de indexerschermen en het overzicht met het nieuwe beheer erop
  (opmaak, toegankelijkheid, geen foutstaat), maar geen browsertest doorloopt de nieuwe handelingen.
- De prestatiemeting meet niet de engine, de worker of de database.
- Gegevensherstel met gevulde nieuwe tabellen was in deze golf niet apart beproefd; sinds golf 3A-plus wel (§0g:
  `test_backup_indexer_tables.py`, PostgreSQL van de testomgeving).
- Geen beveiligingsaudit van het geheel; die volgt in golf 3B.
- Geen review door een reviewer in deze golf.

## 0e. Aanvulling 1.6.0 — echte oorzaak, eerlijke doelen, veiligheid en onderhoud (9 nov 2026)

Gebouwd als acht werkpakketten (zie `docs/dev/PLAN-1.6.0.md` en `docs/dev/v160/*.md`). Elk pakket is apart
gebouwd, door een onafhankelijke reviewer gecontroleerd en verbeterd. Na het samenvoegen volgde een tweede review op
de samenwerking tussen de pakketten: 33 bevindingen (1 blokkerend, 8 belangrijk, 24 klein). De blokkerende: een
1.5.0-back-up (of de back-up vóór de upgrade) terugzetten in 1.6.0 liet MSO niet meer starten. Die is opgelost en
getest, net als alle belangrijke en de zinvolle kleine bevindingen. Twee kleine bewust niet (gemotiveerd in de
reviewnotities): terugdraaien van MSO's eigen Prowlarr-registratie blijft zoals in 1.5.0, en alleen autoheal houdt
rekening met een vergrendelde SABnzbd-configuratie.

Resultaten op de gebouwde 1.6.0-images (eindrun na alle reviews):

| Suite | Resultaat | Bewijs |
|---|---|---|
| Backend (pytest, echte PostgreSQL 16, mocks over echte HTTP) | **789 / 789 geslaagd**, 0 overgeslagen (562 s) | `docs/test-evidence/pytest-junit.xml` |
| Lint (ruff) · web typecheck + eslint · `next build` (20 routes) | 0 meldingen / 0 fouten | — |
| Containerstack smoke/e2e (schema v607) | **19 / 19 geslaagd** | `docs/test-evidence/stack-smoke-report.md` |
| Playwright: 16 schermen (nieuw: Voetafdruk) × donker/licht × 1440/390, axe, overflow, toetsenbord, dialogen, alleen-lezen | **78 / 78 geslaagd**, 0 overgeslagen | `docs/test-evidence/playwright.log`, `docs/screenshots/` (64 png) |
| Alles-in-één image, incl. nieuw scenario 10: upgrade vanaf het 1.5.0-schema (eerst een `pre-upgrade`-back-up, dan migraties 0600–0607) | **10 / 10 geslaagd** | `docs/test-evidence/allinone-report.md` |

Eerlijk over de dialoogtests: in 1.5.0 werden de terugzet- en pauzeerdialoogtest stilletjes overgeslagen. Ze keken
direct na het laden of de knop er was, vóórdat de back-uplijst en de modus binnen waren. De pauzeertest zocht
bovendien de verkeerde rol (`dialog` i.p.v. `alertdialog`). Beide tests wachten nu tot de pagina geladen is en draaien
echt; de dialogen zelf werkten goed.

Nagekeken in broncode in plaats van tegen de echte dienst:
- SABnzbd 5.1.3: het veld `articles_success` in `server_stats` bevat het aantal **mislukte** artikelen
  (`api.py` → `BPSMeter.amounts` → `article_stats_failed`). MSO rekent nu `gelukt = geprobeerd − mislukt`; Eweka's
  "0,4 % gevonden" wordt ±99,6 %. `config&name=test_server` met gemaskeerd wachtwoord plus servernaam, het
  verwerkingslogboek (`stage_log`) en het categoriegedrag ('*' voor een onbekende categorie) volgen dezelfde broncode.
- MediaGuard 0.3.7 (zelfde versie als bij de eigenaar): de leesroutes `instances`, `download-clients`, `health` en
  `provisioning/config`. MSO gebruikt ze optioneel en gaat netjes om met 403/404.

Niet tegen de echte diensten of op echte TrueNAS-hardware geverifieerd: alles hierboven. De controlelijst voor de
echte installatie staat in `docs/HARDWARE_ACCEPTANCE.md` §10.

## 0d. Aanvulling 1.5.0 — Autopilot (5 nov 2026)

Autopilot-regels getest met mocks:
- uitschakelen gebeurt alleen automatisch in Autopilot; verwijderen nooit, ook niet goedgekeurd (`test_foundation.py`,
  `test_autopilot.py`);
- preventie in qBittorrent: je eigen patronen samengevoegd, terugdraaien, controle, video en mappen nooit geraakt
  (`test_torrent_autopilot.py`);
- automatisch servers uit, met bewaking van de laatste server en proef-heraanzet met backoff
  (`test_usenet_autopilot_servers.py`);
- mislukte downloads opnieuw proberen, begrensd (`test_usenet_retry.py`);
- MediaGuard-zoekverzoeken binnen de quota (`test_recovery_autopilot.py`);
- samenvatting en "Wacht op jou" (`test_overview_autopilot.py`), gratis bronnen (`test_costs_free.py`).

Resultaten op de gebouwde images: backend **502 / 502**, containerstack **19 / 19**, Playwright **70 / 70**, alles-in-één
**9 / 9**. Axe vond één nieuwe fout (de kolomkoppen van DiffViewer stonden niet in een rij); die is opgelost voordat
deze 70/70 werd gehaald.

Niet tegen de echte diensten geverifieerd:
- `excluded_file_names` op qBittorrent 5.3;
- `mode=retry` op SABnzbd 5.1.3;
- de automatische zoekverzoeken naar MediaGuard 0.3.7.

## 0c. Aanvulling 1.4.0 — van melden naar oplossen (5 nov 2026)

Nieuwe voorstellen hebben elk tests met mocks. Gecontroleerd wordt: het voorbeeld klopt, Alleen-lezen blokkeert,
goedkeuring is nodig, nooit automatisch bij verwijderen of uitschakelen, controle na toepassen, terugdraaien waar dat
kan, auditregels aanwezig, en geen geheimen in logs of audit:
- **Malware-opruiming** (`test_torrent_cleanup.py`). Er wordt nooit een niet-verdachte torrent verwijderd, en nooit
  meer dan het voorbeeld toont: een gewijzigde lijst wordt geweigerd. De blokkade via MediaGuard is alleen toegestaan
  met `blocklist=true&remove_from_client=false`.
- **Servers uitschakelen** (`test_usenet_disable_failing.py`), **fallback versturen** (`test_recovery_fallback.py`),
  **tuningbundel**.
- **Evaluators**: synthetische meetreeksen (beter, slechter → automatisch terugdraaien met `change.auto_rolled_back`,
  onvoldoende data, niet van toepassing).
- **Prowlarr-test zonder zoekterm**: ≥ 1 item zodra er een eigen bron is (header-index of Spotweb).
- **Herstel van een back-up**: de audit blijft behouden (blijft groen).

Resultaten op de gebouwde images: backend **454 / 454**, containerstack **19 / 19**, Playwright **70 / 70** (15 schermen ×
licht/donker × 1440/390), alles-in-één **9 / 9**.

Niet tegen echte diensten geverifieerd:
- echte qBittorrent `torrents/delete`;
- de wachtrij- en blokkeerroute van MediaGuard 0.3.5 (gecontroleerd tegen de broncode van `aec9e64`);
- echte NNTP-providers voor STAT;
- echte Prowlarr-registratie.

## 0b. Aanvulling 1.3.1 — fixes uit de hertest (5 nov 2026)

Hertest op de echte TrueNAS (Cowork): 25 geslaagd, 3 gedeeltelijk, 1 mislukt (registratie in Prowlarr), 11 geblokkeerd
(TrueNAS-onderdelen en telefoon, door keuze of door ontbrekende middelen). Alle problemen zijn verwerkt. Herhaalde tests:
backend **401 / 401**, containerstack **19 / 19**, Playwright **70 / 70**, alles-in-één **9 / 9**.
Registratie in Prowlarr is alleen tegen een mock getest die de validatie van Prowlarr nabootst; niet tegen een echte Prowlarr.

## 0a. Aanvulling 1.3.0 — fixes uit de echte TrueNAS-test (5 nov 2026)

De eerste echte test (Claude Cowork op de TrueNAS van de gebruiker, rapport 4 nov) vond 11 groepen problemen
(P1–P11). Alle groepen zijn verwerkt. Het bevriezen van *Ontbrekend & herstel* (P6) kon niet worden nagespeeld; de
pagina heeft nu paginering en een detaildialoog. Of dat het bevriezen oplost, moet op de echte installatie worden
gecontroleerd. Herhaalde tests op de gebouwde images:
- Backend: **383 / 383** geslaagd (`docs/test-evidence/pytest-junit.xml`).
- Containerstack met mocks: **19 / 19** (`docs/test-evidence/stack-smoke-report.md`).
- Playwright: **70 / 70**, inclusief de nieuwe dialoogtests (focus blijft in het invoerveld, dialoog past op 420 px
  hoogte, deeplink naar Bedrijfsmodus). Axe vond nog 2 nieuwe toegankelijkheidsfouten (contrast van grijze rijen,
  scrollbare lijst zonder focus); die zijn opgelost voordat deze 70/70 werd gehaald.
- Alles-in-één image: **9 / 9**.
Nog niet geverifieerd op echte hardware: zie §7 van het Cowork-rapport (TrueNAS-instellingen, Prowlarr-registratie, telefoon).

## 0. Aanvulling 1.1.0 — alles-in-één image (3 nov 2026)

`tests/stack/allinone_test.py` tegen de gebouwde image: **9 / 9 scenario's geslaagd**
(`docs/test-evidence/allinone-report.md`): start als root op lege map (eigenaar → 568, alle processen behalve
dumb-init als 568), setup/login/CSRF + SABnzbd-koppeling, back-up + herstel, `docker restart`, harde kill (SIGKILL) met
achtergebleven `postmaster.pid`, netjes stoppen (0,5 s), start als `--user 568`, duidelijke foutmelding bij een
root-map, geen geheimen in de log. Backend opnieuw: 311 tests geslaagd (incl. nieuwe socket-URL-test).
Niet geverifieerd: het TrueNAS Custom App-formulier op echte hardware.

## 1. MediaGuard bit-voor-bit ongewijzigd (acceptatiecriterium 1)

- Lokale referentiekloon `lvos04/media-guard-ultimate@e92c2acc`: HEAD gelijk, `git status --porcelain --ignored`
  leeg, SHA-256 over index én over alle werkbestanden identiek aan de meting vóór de bouw.
- Deze sessie had uitsluitend **leestoegang** op MediaGuard; er is niets gepusht, geen PR, geen branch.
- De remote van MediaGuard kreeg tijdens de bouw 3 nieuwe commits (`2a2d794`, `f76ad67`, `202dccc`) vanuit
  een **andere** MediaGuard-werksessie (encoder, migratiewizard, release-workflow). Geen van de bestanden waar
  MSO op leunt (wanted-API, auth, policy, Prowlarr-categorieën/tags, `mg.css`) is daarin gewijzigd.
- Testcode controleert dat MSO-broncode geen MediaGuard-DB/paden/tabellen gebruikt
  (`test_mediaguard_integration.py`).

## 2. Acceptatiecriteria (plan §0) — status

| # | Criterium | Status | Bewijs |
|---|---|---|---|
| 1 | MediaGuard ongewijzigd | ✅ | §1 |
| 2 | Zelfstandig met werkende login | ✅ | stack: setup/login/logout/rollen; Playwright login via formulier |
| 3 | Verbindingstest + uitlezing van 3 bestaande systemen | ✅ tegen mocks, ⚠ echt niet geverifieerd | stack `koppelingen`: Prowlarr, SABnzbd, qBittorrent (+ MediaGuard) getest en uitgelezen |
| 4 | Effectieve, cyclusvrije Newznab/Torznab | ✅ | `test_newznab_server.py`, `test_search_origin.py` (zonder bewaking 7 geneste zoekopdrachten, met bewaking 1); `/newznab/api?t=caps` en `/torznab/api?t=caps` via de webpoort |
| 5 | Vier bibliotheekcategorieën correct | ✅ | `test_domain.py`, categorie-matrix in `test_search_service.py`, `test_newznab_server.py`, `test_recovery_quality.py` |
| 6 | Privacy/seeding/AV1-grenzen gerespecteerd | ✅ | vergrendelde instellingen; `test_torrent_engine.py` (geen DHT/trackers op private, geen delete-aanroep, seedverplichtingen), hardlink-rapportage read-only |
| 7 | Rollback en herstartveilige jobs | ✅ | change-set-tests, migraties down/up, stack: crash-job hervat, worker SIGKILL, restart/down-up, back-up/herstel |
| 8 | Visueel en toegankelijk als MediaGuard | ✅ | gedeelde tokens/componenten (PROVENANCE), axe WCAG 2.2 AA 0 serious/critical op alle schermen/thema's/breedtes, screenshots naast MediaGuard-referentie vergeleken |
| 9 | Bewijs uit CI, testlogs, schermopnamen | ✅ lokaal, ⚠ CI-workflow aanwezig maar niet op GitHub gedraaid | `docs/test-evidence/`, `docs/screenshots/`, `.github/workflows/ci.yaml` |
| 10 | Eén complete TrueNAS-installatiehandleiding | ✅ (niet op hardware geverifieerd) | `docs/TRUENAS_INSTALL.md` |
| 11 | Reële, begrensde kosten/benefit-analyse | ✅ | `test_costs_analysis.py` (geen garantieteksten, onzekerheidsmarges, dekking) |

## 3. Plan §7 — testmatrix

| Plan §7 | Waar getest | Resultaat |
|---|---|---|
| 1 MediaGuard git status voor/na | §1 | ✅ |
| 2 Standalone stack, persistentie, login/logout | stack-smoke 1–6, 15–16 | ✅ (TLS/reverse proxy: alleen gedocumenteerd) |
| 3 Prowlarr: stats, test, indexerstatus, tag mapping, geen query loop | `test_indexers_prowlarr.py`, `test_search_origin.py` | ✅ mock; echte sandbox-Prowlarr niet beschikbaar |
| 4 SABnzbd: verlopen account, auth, artikel ontbreekt, succes; per server; prioriteit read-only/dry-run/apply/revert | `test_sabnzbd_*.py`, `test_usenet_*.py` | ✅ |
| 5 qBittorrent: public/private, rate policies, ratio/seedtime, stalled, tracker fail, disk pressure, auto-tune rollback, geen dataverlies | `test_torrent_engine.py`, `test_qbittorrent_connector.py` | ✅ |
| 6 Newznab/Torznab XML/caps/TV/movie/search, paginering, categorie | `test_newznab_server.py` | ✅ |
| 7 MediaGuard online/offline, capability-detectie, geen dubbele agents | `test_mediaguard_integration.py` | ✅ |
| 8 Matrix tv/anime/films/animefilms × audio/HDR, geen policy bypass | `test_recovery_quality.py` | ✅ |
| 9 Playwright responsive, donker/licht, toetsenbord, contrast, geen overflow, geen mock-knoppen | `apps/web/e2e/screens.spec.ts` | ✅ 68/68 |
| 10 Restore corrupt/ontbrekend, job restart, rechten, redactie, SSRF, CSRF, rollen | `test_foundation.py` + stack 7–14, 18 | ✅ |
| 11 QA-rapport met beperkingen | dit document | ✅ |

## 4. Fault injection (uitgevoerd)

Prowlarr: auth, time-out, categoriefout, 500, malformed XML. Newznab: auth, time-out, malformed, 500,
categoriefout, leeg, rate limit, geen tvsearch. SABnzbd: verlopen account, auth, ontbrekende artikelen.
NNTP: verlopen, auth geweigerd, te veel verbindingen, block op, 502-greeting, onbereikbaar, TLS-fout, time-out.
qBittorrent: auth, sessieverloop (403 → herlogin), oude versie zonder endpoints, firewalled, schijfdruk.
MediaGuard: offline (503/gesloten poort), auth, ontbrekende routes, geen OpenAPI, quotum op, noodstop.
Stack: worker SIGKILL, verlopen job-lease, beschadigde/ontbrekende back-up, volledige herstart.

## 5. Gemeten resources (sandbox, géén TrueNAS-meting)

| Container | Geheugen rust | Geheugen belasting | CPU max belasting |
|---|---|---|---|
| postgres | 29 MiB | 47 MiB | — |
| api | 59 MiB | 61 MiB | 108 % (1 core) |
| worker | 54 MiB | 54 MiB | < 1 % |
| web | 37 MiB | 41 MiB | — |

Belasting: 480 API-verzoeken via de webproxy, 8 parallel: 0 fouten, p95 99 ms. Afgeleide ondergrens
(gedocumenteerd in OPERATIONS.md): 1 GB RAM vrij, 2 CPU-threads.

## 6. Bekende beperkingen

- Alle externe diensten zijn mocks gebaseerd op publieke API-documentatie/referentiebron; echte gedragsdetails
  (SABnzbd-foutteksten bij verlopen accounts, qBittorrent-versiegrenzen voor API-keys en trackerstatussen 5/6)
  zijn niet tegen echte software geverifieerd.
- SABnzbd levert NZB's niet via de API terug: artikeltests werken voor door MSO verstuurde of geüploade NZB's.
- SABnzbd-historie geeft geen bytes per server per job; bijdrage per provider is passief per dag en
  expliciet per test (met dekking/betrouwbaarheid), niet per download.
- Indexer-uitschakelsimulatie is vaak "onbekend" tot er genoeg overlapgegevens zijn verzameld.
- Torrent-tuning maakt elk uur hoogstens één *voorstel* (ook als auto-tune uit staat); toepassen gebeurt niet automatisch.
- Mobiel getest op 390 px; 360/1280 alleen via CSS-breakpoints, niet apart gescreenshot.
- CI-workflow is aanwezig maar niet op GitHub gedraaid; images op ghcr.io bestaan pas na een `v*`-tag.
