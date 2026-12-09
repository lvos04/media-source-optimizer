# SECURITY_AUDIT.md: onafhankelijke beveiligingsaudit van de eigen indexer-engine (§19)

- **Repo / branch:** `media-source-optimizer`, `feat/prowlarr-vervanging`
- **Eindcommit:** `cc5dd8c`
- **CI op de eindcommit:** run 87, volledige set, 9 van 9 jobs `success`
- **Auditor:** rol N5, onafhankelijk en alleen-lezen (niets in de repo gewijzigd; proeven buiten de repo)
- **Eindoordeel N5:** **`DOORLATEN`** (ronde 2b)
- **Datum:** 2026-12-09
- **Status van de branch:** Bezig (niet uitgebracht, alleen tegen simulators beproefd; zie §7)

Dit document vat de drie auditrapporten van N5 samen (ronde 1, ronde 2, ronde 2b). Het voegt geen eigen oordeel toe:
wat hier staat, staat in die rapporten. Waar de auditor iets niet zelf heeft gedraaid of niet heeft gelezen, staat
dat erbij.

Let op de naamgeving: **N5** is de rol van de auditor; **N1 t/m N12** zijn bevindingnummers. De bevinding "N5" is
dus iets anders dan de auditor N5.

## 1. Verloop

| Ronde | Beoordeeld | CI | Oordeel | Blokkerend / belangrijk / klein |
|---|---|---|---|---|
| 1 | diff `d5f1dbd..8e69f14` | run 84 op `8e69f14`: 9/9 `success` | TERUGSTUREN | 2 / 6 / 6 |
| 2 | diff `8e69f14..aabc428` (commits `53d70ea`, `aabc428`) | run 86 op `aabc428`: 9/9 `success` | TERUGSTUREN | 1 nieuw (R2-1) / 0 / 5 nieuw; alle punten uit ronde 1 DICHT |
| 2b | diff `aabc428..cc5dd8c`, uitsluitend R2-1 | run 87 op `cc5dd8c`: 9/9 `success` | **DOORLATEN** | 0 / 0 / 3 nieuw |

Eerlijk over het verloop:

- Ronde 2 eindigde opnieuw met TERUGSTUREN. Volgens de werkwijze is dat een harde stop; het besluit over R2-1 lag
  volgens het rapport bij de regisseur. Ronde 2b is daarna een derde, smalle beoordeling van alleen het herstel van
  R2-1. Het besluit zelf staat niet in de auditrapporten.
- R2-1 is niet door het herstel van ronde 2 ontstaan. De auditor meldt zelf dat dit pad in ronde 1 is gemist (daar
  is alleen de ophaallaag op adressen getoetst).
- Ronde 2b beoordeelt alleen R2-1. De overige punten zijn in ronde 2 voor het laatst beoordeeld, op `aabc428`.

## 2. Gesloten bevindingen

De ernst is die uit ronde 1 (N10, N11 en N12 waren daar klein; ze staan hier omdat ze hersteld en DICHT verklaard
zijn). Paden zijn relatief aan `apps/core/mso/features/`, tests aan `apps/core/tests/unit/`.

### 2.1 Blokkerend

| Nr | Bevinding | Herstel | Bewijs van N5 | Commit |
|---|---|---|---|---|
| B1 | ReDoS: de regexkeuring van definities liet catastrofale uitdrukkingen door (optionele delen binnen een lus); `re` houdt het hele proces vast, ook de noodstop | `indexer_definitions/parser.py`: elke kwantor binnen een lus wordt geweigerd (ook `?`, `??`, `{0,1}`, `{1}`-omhulsels, atomaire groepen); eindige herhaling hooguit 100; keuzes buiten een lus begrensd (`MAX_REGEX_WAYS` = 4) | Beide patronen uit ronde 1 geweigerd; 58 varianten, elk in een apart proces met tijdgrens: geen enkele toegelaten uitdrukking loopt vast. Traagste toegelaten geval 0,3 tot 0,8 s (begrensd, zie R2-4). Test: `test_indexer_definitions_parser.py` | `53d70ea` |
| B2 | De toegangsklasse werd nergens opgeslagen; elke bron draaide als K7 (lokaal net toegestaan), ook publieke bronnen uit de catalogus | `indexers/registry.py` schrijft `access_class`; een rij zonder klasse krijgt K1; `indexer_engine/health.py` geeft zonder klasse K1 (`public_only=True`); ontdekking, overstap en API geven de klasse mee; K8 en onbekende waarden geven `ValueError` / 422 | Ketentest `save` → rij → `bind` → `fetch` en `resolve_download` weigert RFC1918, ULA, loopback, 6to4, NAT64 en een doorverwijzing naar binnen zonder dat het transport iets ziet; K7 alleen uitdrukkelijk (`test_indexer_access_class.py`, job `python`, run 86). Door de auditor gelezen, niet zelf gedraaid | `53d70ea` |
| R2-1 | Restpad van B2: proef (stap 10 van de ontdekking), periodieke gezondheidscontrole, caps en zoeken liepen voor Newznab-achtige rijen via de oude directe client, die geen klasse kent, de poort niet beperkt en het adres niet vastpint. Blinde SSRF (alleen GET, geen doorverwijzing) naar het lokale net voor een bron met publieke klasse | `indexers/registry.py`: één schakelaar `legacy_client_ok(row)` (alleen K7 én Newznab-vorm). Voor elke andere rij lopen `registry.test`, `health_job`, `ensure_caps` en `registry.search` via de engine; `search/native.py` (`uses_engine`) kiest voor niet-K7 altijd de engine; `client_for` weigert fail-closed met `ValueError` bij elke klasse behalve K7, ook een ontbrekende | Zie §3 | `cc5dd8c` |

### 2.2 Belangrijk

| Nr | Bevinding | Herstel en bewijs | Commit |
|---|---|---|---|
| N1 | Het onbepaalde IPv6-adres `::` ontbrak in de altijd-geblokkeerde lijst | `::/128` in `_ALWAYS_BLOCKED` (`mso/security.py`); geldt in `check_url` en `resolve_pinned` vóór en los van `public_only`, dus ook in K7. Test dekt het letterlijke adres, een naam die ernaar oplost en beide standen (`test_indexer_access_class.py`) | `53d70ea` |
| N2 | Vijf adapters (`rss`, `http_json`, `http_xml`, `html`, `definition`) waren via geen productpad te koppelen | `adapter`, `definition_id` en `mapping` zijn via `registry.save` en de indexer-API (rol admin) op te slaan. Geen omweg om de beveiliging gevonden: de adapter keurt de veldtoewijzing bij het opslaan, `definition` eist een actieve definitie, en elke adapter haalt op via `ctx.fetch` met de klasse van de rij. Beperkingen: geen scherm, geen inloggeheim behalve `api_key`, de ontdekking maakt alleen Newznab-achtige rijen aan | `53d70ea` |
| N3 | Kanariefase van definities werkte zonder metingen en werd na 24 uur vanzelf actief | `indexer_definitions/updater.py`: promotie alleen bij minstens 20 metingen én geen verslechtering; anders blijft de kanarie staan tot een beheerder kiest. De zoekdienst meldt uitkomsten echt aan de Update Manager. Proef van de auditor: uitkomsten komen bij de juiste versie aan, een limiet telt niet, 3 van 30 bindingen nemen de kanarie | `53d70ea` |
| N4 | Autopilot-handelingen "ontzien" en "prioriteit" hadden geen effect op het zoeken maar werden als toegepast vastgelegd | `search/native.py` en de planner lezen `search_hints()`; volgorde: ontzien, vastgelegde volgorde, score. Test met de echte Autopilot-klasse toont vier verschillende volgordes (`test_search_orchestrator_profiles.py`, door de auditor lokaal gedraaid, groen). De hint `off` wordt niet gelezen; uitzetten loopt via `enabled` | `53d70ea` |
| N5 (bevinding) | `DefinitionAdapter.resolve_download` miste de inhoudscontrole en magnet-validatie | De keuring staat in `BaseAdapter.verified` en wordt door beide gebruikt: `check_nzb` / `check_torrent`, releasepoort, magnet uit een doorverwijzing gevalideerd (`test_indexer_definitions_interpreter.py`, lokaal gedraaid, groen) | `53d70ea` |
| N6 | Verplichte beveiligingstests niet herleidbaar; geen gerichte SQL-injectietest | `test_indexer_security_sqli.py` (8 aanvallen × 2 tests): de aanvalstekst moet letterlijk in de kolom staan, een getuige-rij en vijf tabellen moeten het overleven, geen pad mag een serverfout geven. Niet tautologisch bevonden. `INDEXER_SECURITY_THREAT_MODEL.md` §5a wijst per verplicht punt het werkelijke testbestand aan en meldt zelf wat ontbreekt | `53d70ea`; getuige hersteld in `aabc428` |

### 2.3 Klein, wel hersteld

| Nr | Bevinding | Herstel en bewijs | Commit |
|---|---|---|---|
| N10 | `discovery.disable` / `reactivate` zonder controle op beheermodus of noodstop | Beide eisen beheermodus en weigeren tijdens de noodrem (409); test op functie en route (`test_indexer_discovery_workflow.py`). Kanttekening: R2-3 | `53d70ea` |
| N11 | Dashboardtellingen telden de 9 voorbeeldregels mee | `by_class`, `by_lifecycle` en `catalog_by_cost` tellen alleen echte regels; `examples` staat apart. De web-UI toont dat aparte aantal nog niet | `53d70ea` |
| N12 | Tegenstrijdigheden in documenten; kringimport | De twee tegenstrijdigheden in `TEST_RESULTS.md` en de checklist zijn weg; acht modules elk als eerste import in een verse interpreter geladen, alle exit 0. **Niet** aangepakt: vergrendeling van `StateStore`, UI voor definitierondes | `53d70ea` |

`aabc428` bevat daarnaast de bijgewerkte OpenAPI-export; die is door de auditor alleen op de diff bekeken.

## 3. Bewijs voor R2-1 (ronde 2b, `cc5dd8c`)

**Alle paden voor een niet-K7-rij lopen via de engine.**

| Pad | Route voor niet-K7 |
|---|---|
| `registry.test` (ook stap 10 van de ontdekking) | `_engine_test` → `health.check_row` → adapter → `ctx.fetch` |
| `health_job` | `_engine_test`; de directe client alleen in de K7-tak |
| `ensure_caps` | `_engine_caps` → `NewznabAdapter.caps_document` → `ctx.fetch` |
| `registry.search` | `_engine_search` → `native.listing` / `native.search`, vóór `client_for` |
| `search/native.py`, `uses_engine` | altijd engine, ook met `search.native_engine` uit |
| `client_for` | `ValueError` bij elke klasse behalve K7 (ook ontbrekend) |

Het beleid zit op één plek: `AdapterContext.fetch` zet `public_only` voor elke klasse behalve K7; de ophaallaag
pint het opgeloste adres vast, weigert elke poort buiten `CATALOG_PORTS` (80, 443, 8080, 8443) en gebruikt per
verzoek een nieuwe client met `trust_env=False`. K8 en onbekende klassen worden vóór elk verzoek geweigerd.

**Geen ander pad naar de directe client.** `NewznabClient(` wordt op precies één plek gemaakt, in `client_for`. Alle
aanroepers van `registry.test` en `registry.search` zijn nagelopen (indexer-API, ontdekking, Autopilot,
schaduwvergelijking van de overstap, zoekdienst). De proef met een niet-opgeslagen sleutel neemt de klasse van de
opgeslagen rij over; zonder opgeslagen rij geldt K7 en is de proef alleen voor een beheerder.

**Mutatieproef: 6 van 6 mutaties gevangen.** Test `test_publieke_bron_loopt_nooit_via_de_directe_client`, kernproef
met PostgreSQL 16 in een tijdelijke kopie buiten de repo. De getuige (`httpx.Client.send`) ligt onder zowel de
directe client als de engine; de tegenproef met dezelfde rij als K7 levert 2 verzoeken op.

| Variant | Uitslag | Exit |
|---|---|---|
| code van `cc5dd8c` (uitgangspunt) | test groen | 0 |
| code van `aabc428` + nieuwe test | faalt bij de proef (uitslag `ok`) | 1 |
| alleen `registry.test` terug naar oud | faalt bij de proef | 1 |
| alleen `health_job` terug naar oud | faalt: `ok` in plaats van `blocked_by_policy` | 1 |
| alleen `ensure_caps` terug naar oud | faalt: caps-document opgehaald in plaats van `{}` | 1 |
| alleen `registry.search` terug naar oud | faalt: geen `blocked_by_policy` | 1 |
| alleen de weigering in `client_for` weg | faalt: `DID NOT RAISE ValueError` | 1 |

Elk van de vijf herstelde paden heeft dus een eigen bewering die het oude gedrag vangt.

**CI-run 87** (`workflow_dispatch`, volledige set) op `cc5dd8c`: `python`, `web`, `images (core)`, `images (mocks)`,
`images (web)`, `mediaguard_contract`, `allinone`, `stack`, `e2e`, elk `success` bij poging 1. Het is de enige run
op deze commit. Ter vergelijking run 86 op `aabc428`: `python` 2684 passed, 3 skipped, 1 xfailed; `web` 222 tests;
`e2e` 237 passed. Voor run 87 heeft de auditor de jobstatus vastgelegd, niet de aantallen per job.

## 4. Geverifieerde onderdelen (§14 en §18)

Oordeel van ronde 1 op `8e69f14`, aangevuld met het herstel uit ronde 2 en 2b. "Gelezen" betekent: uit de code en
de CI-logs afgeleid, niet zelf op een draaiende stack beproefd.

| Onderdeel | Bevinding van N5 | Kanttekening |
|---|---|---|
| **SSRF en adrespinning** | De ophaallaag pint het adres per hop (SNI op de hostnaam, `trust_env=False`), controleert alle teruggegeven adressen, volgt hooguit 3 doorverwijzingen met nieuwe controle per hop en stuurt geheimen alleen naar de eerste oorsprong. Loopback in decimale, octale, hex- en ipv4-mapped schrijfwijze geweigerd; link-local en metadata-adressen altijd; `::` sinds N1. Publieke klassen: alleen publieke adressen en de vaste poortlijst, op elk pad sinds R2-1 | K7 (eigen diensten) mag bewust naar het lokale net. Restpunt K-3 |
| **XML, JSON, YAML** | Alle XML via één functie (defusedxml; DTD, entiteiten, externe verwijzingen en XInclude geweigerd; knoop- en dieptegrens). JSON met dieptegrens. De eigen YAML-lezer weigert ankers, aliassen en tags. Omvang begrensd ná decompressie. Geen `eval`, `exec`, `compile`, `pickle`, `yaml.load`, `subprocess` of sjabloonmotor in de nieuwe modules | — |
| **ReDoS** | Regexkeuring weigert elke herhaling binnen een lus (B1) | Geen tijdgrens op het uitvoeren zelf; één stap kan tot ongeveer 0,8 s duren (R2-4). Het dreigingsmodel zegt dit nu zelf |
| **Geen CAPTCHA-omzeiling** | K8 (challenge/CAPTCHA) wordt geweigerd in de parser, de ontdekking, de Autopilot en `ctx.fetch`. Geen code voor omzeilen, oplossen of accountregistratie gevonden: 0 treffers | — |
| **Geheimen en kluis** | `ConfigSchema` weigert geheimnamen in gewone opties; fouten gaan door redactie; `RecoveryResult` redigeert titel en weigerreden. De back-up sluit de tabel `secrets` standaard uit en bevat nooit het kluissleutelbestand. De nieuwe modules roepen de AI-functie niet aan. De overstap leest van auth-velden alleen de namen, bewaart de eigen sleutel in de kluis en wist die bij terugval | — |
| **SQL-injectie** | Overal gebonden parameters (f-strings alleen voor vaste kolomnamen); gerichte test sinds N6 | De statische controle uit het dreigingsmodel bestaat niet als aparte test (gemeld in §5a) |
| **Rollen en CSRF** | Alle routes onder `/indexer-engine`, `/definitions`, `/discovery`, `/scoring`, `/search-orchestrator`, `/prowlarr-migration`, `/indexer-autopilot`, `/indexer-costs` hebben een rolvereiste; CSRF geldt voor elke niet-veilige methode. Web: geen `dangerouslySetInnerHTML`; elk pad in de webclient bestaat in de kern | Gelezen |
| **Noodstop en alleen-lezen** | Gehandhaafd in `_dispose` van de Autopilot; sinds N10 ook bij uitzetten en terugzetten in de ontdekking | R2-3, N9 |
| **Autopilot, vier modi** | Vier modi (standaard `advies`), `manual_override` en cooldowns worden gehandhaafd; hints hebben sinds N4 werkelijk effect op het zoeken | N9: de automatische terugdraai van een experiment kijkt niet naar de modus |
| **Cost Optimizer zegt nooit op** | De kostenmodule simuleert alleen: `NOOIT_OPZEGGEN`, `cancelled_anything: False`, geen uitgaande calls | `indexer_costs/engine.py` is alleen gegrept, niet volledig gelezen |
| **Geen Prowlarr-afhankelijkheid** | `search.native_engine` staat standaard aan; het Prowlarr-pad loopt alleen als de koppeling is ingesteld én aan staat. 0 verborgen afhankelijkheden gevonden. De overstap doet bij Prowlarr alleen GET | Prowlarr is in alle proeven een mock |
| **Kringen en herhalen** | `chain.admit` weigert een verzoek dat al langs MSO kwam en begrenst op 2 hops; de orchestrator herhaalt niet; breaker en limiter begrenzen `Retry-After` | — |
| **Licentie (clean-room, GPL-3.0)** | `LICENSE` (GPL-3.0) aanwezig; de modules verklaren een eigen ontwerp. De 9 catalogusregels zijn eigen voorbeelden op gereserveerde namen. Vermeldingen van andere projecten zijn beschrijvend; geen overgenomen definities of code aangetroffen | Alleen op trefwoorden en opzet beoordeeld, **geen tekstvergelijking** met andere projecten. Open punt L-1 van de checklist (licenties van derden nalezen) staat nog open |
| **Eerlijkheid van de documenten (§18)** | In ronde 1 onjuist op twee punten (B1, B2) en onvolledig (N2, N3, N4, N6, N12); in ronde 2 gecorrigeerd. De alinea over R2-1 in het dreigingsmodel is in `cc5dd8c` bijgewerkt | Vijf documenten zijn niet regel voor regel getoetst (§7) |

## 5. Open vervolgpunten (klein)

Geen van deze punten is blokkerend of belangrijk bevonden. Geen ervan is hersteld.

| Nr | Punt | Waarom klein |
|---|---|---|
| N7 | HTML-adapter: `select` valt buiten het tijdbudget van 2 s (gemeten 1,9 s bij 690 KB geneste rijen) | Begrensd door de knoopgrens van 50 000; geen bevriezing |
| N8 | De totale tijdgrens van `fetch` telt verbinden en eerste byte per hop niet mee; bij vier hops ruwweg vier keer de hop-timeout | Begrensd, geen onbeperkte hang |
| N9 | De automatische terugdraai van een experiment negeert modus `advies` en de hoofdschakelaar | Veilige richting (terug naar de oude stand), wel een schrijfactie buiten de gekozen modus |
| R2-2 | Een via de overstap overgenomen indexer op een LAN-hostnaam krijgt een publieke klasse en werkt pas na een keuze voor K7; de overstap toont die keuze niet als stap | Veilige kant, gedocumenteerd |
| R2-3 | Tijdens de noodrem kan een beheerder een bron via de ontdekking niet uitzetten, terwijl uitzetten de veilige richting is | Zo gevraagd in ronde 1; overweeg alleen `reactivate` te blokkeren |
| R2-4 | Eén regexstap kan tot ongeveer 0,8 s duren; het budget wordt alleen tussen stappen gecontroleerd | Begrensd en polynomiaal; `MAX_REGEX_LOOPS` naar 3 halveert dit ruim |
| R2-5 | Een eerste versie van een definitie heeft geen actieve voorganger, krijgt dus nooit metingen en wordt alleen door een beheerder actief | Veilig, niet beschreven |
| R2-6 | `TEST_RESULTS.md` bevat buiten de beoordeelde diffs (tabel bovenaan) nog een verboden statuswoord | Alleen tekst; niet in de toegevoegde regels |
| K-1 | De R2-1-test raakt `native.uses_engine` niet rechtstreeks | Geen lek: twee lagen erachter vangen het (omleiding in `registry.search`, weigering in `client_for`) |
| K-2 | De R2-1-testrij combineert een intern adres met een poort buiten de lijst; de test scheidt die twee controles niet | De scheiding staat wel in de SSRF-test van de ophaallaag |
| K-3 | Een resultaat in `release_cache` zonder `data.adapter` wordt nog opgehaald met `safe_fetch` (adrescontrole per stap, zonder vastgepind adres) | Kan voor een publieke bron alleen een resultaat van vóór dit herstel zijn; verdwijnt met de verlooptijd van de cache |

Ook open, door de bouwer zelf gemeld: geen vergrendeling van `StateStore` tussen API en worker; geen UI voor
definitierondes, promote/release en catalogusimport (alleen API).

## 6. Advies van N5 dat blijft gelden

- Laad een echte catalogus pas na L-1 (licenties) en met een eigen herkomstregel per bron; de meegeleverde catalogus
  bevat alleen voorbeeldregels die nooit beproefd worden.
- Bestaande, handmatig ingevoerde indexers houden K7 (kolomstandaard van migratie 0700). Wie zo'n bron als publiek
  wil behandelen, moet de klasse zelf wijzigen.

## 7. NIET GEVALIDEERD

- **Geen echte TrueNAS.** Niets is op een NAS geïnstalleerd, bijgewerkt of teruggezet; rechten, datasets en de
  Custom App zijn daar niet beproefd.
- **Geen echte indexers, providers, Prowlarr, MediaGuard, mediaserver of accounts.** Alle bronnen zijn simulators
  of mocks; naamsopvraag en transport in de SSRF-proeven zijn nagebootst, niet tegen een echte interne dienst.
- **Geen draaiende stack door de auditor.** Geen docker build, geen browser, geen npm install. Gedrag van routes is
  uit code en CI-logs afgeleid. Uitzondering: de mutatieproef van ronde 2b draaide met PostgreSQL 16.
- **Databasetests van ronde 2** (ketentest B2, N2, N6, N10, N11) zijn door de auditor gelezen, niet zelf gedraaid;
  het oordeel steunt op job `python` van run 86. De volledige testset is in ronde 2b niet lokaal herhaald; daarvoor
  geldt run 87.
- **Niet volledig gelezen:** `scoring/*`, `search_orchestrator/{planner,cache,concurrency,recovery}.py`,
  `prowlarr_migration/{shadow,plan}.py`, `discovery/{catalog,classify}.py`, `indexer_costs/engine.py` (in ronde 1
  alleen gegrept; enkele zijn in ronde 2 gericht gelezen).
- **Niet punt voor punt tegen de code gelegd:** `PERFORMANCE_RESULTS.md` (cijfers niet nagerekend),
  `MEDIAGUARD_NATIVE_INTEGRATION.md`, `PROWLARR_MIGRATION_GUIDE.md`, `AUTONOMOUS_INDEXER_DISCOVERY.md`,
  `INDEXER_ENGINE_ARCHITECTURE.md`.
- **Licentie:** geen tekstvergelijking met andere projecten.
- **Toewijzing van verplichte tests (§5a):** een telling op testnamen; niet elke rij is inhoudelijk herbeoordeeld.
- **Jobs `allinone` en `stack`:** status `success` vastgelegd, logs niet apart nagelezen in ronde 2 en 2b.
- **N7, N8, N9** en de kleine punten uit ronde 2 en 2b zijn na hun melding niet opnieuw beoordeeld.
- **Dit document zelf** is geen nieuwe audit: de drie rapporten zijn samengevat, niets is opnieuw beproefd.
