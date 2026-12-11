# Uitvoeringschecklist — Prowlarr-vervanging in MSO

**Status: Bezig.** Bijgewerkt in golf 3A op de branch `feat/prowlarr-vervanging`: per onderdeel staan de werkelijke
implementatiebestanden en het testbewijs. De golven 1 en 2 zijn gebouwd en samengevoegd op deze branch; uit golf 3
zijn alleen de prestatiemeting en de documentatie begonnen. Runnummers en aantallen: `TEST_RESULTS.md` §0f.

Bijbehorend: `PROWLARR_FEATURE_PARITY.md` (functies F-xx), `INDEXER_ENGINE_ARCHITECTURE.md` (ontwerp, "A §n"),
`INDEXER_SECURITY_THREAT_MODEL.md` (dreigingen, "T §n").

## 1. Regels voor deze checklist

- **Status** is per onderdeel `Niet gestart` of `Bezig`. Een andere waarde bestaat hier niet; of een onderdeel
  inhoudelijk af is, blijkt uit de kolom **Testbewijs** (commando, slotregel, exitcode, CI-run op de eindcommit) en
  uit het oordeel van de reviewers in de PR.
- **Testbewijs** is leeg tot er een echte run is. Niets wordt ingevuld op basis van verwachting. Zware runs
  (image bouwen, stackproef, E2E, prestatieproef) gaan via het testslot; is er geen slot, dan staat er
  "NIET GEDRAAID (geen testslot)".
- **Eén schrijver per bestand per golf.** De tabel in §4.3 is bindend: een spoor schrijft alleen in zijn eigen
  mappen. Wie een bestand buiten zijn spoor nodig heeft, meldt dat als open punt; het komt in golf 2.
- Alles tegen simulatoren en lokale testgegevens. Niets tegen een echte NAS, Emby, indexer of account.
- De verplichte beveiligingstests uit T §5 horen bij het onderdeel waar ze genoemd staan; zonder die test blijft
  het onderdeel `Bezig`.

## 2. Golven in één oogopslag

| Golf | Inhoud | Parallel | Voorwaarde |
|---|---|---|---|
| **0** | Fase 0: deze vier documenten; besluiten L-1 en L-2 | — | — |
| **1** | Acht sporen: bouwstenen in eigen mappen, nog niet aangesloten op de bestaande zoekdienst | 8 | golf 0 gemerged; L-2 besloten (voor S3) |
| **2** | Aansluiten op bestaande modules en de UI | 4 (+1 optioneel) | alle sporen van golf 1 gemerged |
| **3** | Proeven over het geheel, image, MediaGuard-contractproef, documentatie | 3 | golf 2 gemerged |

## 3. Golf 0 — Fase 0

| # | Onderdeel | Status | Implementatiebestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| G0-1 | Functiepariteit en licentie-audit | Bezig | `PROWLARR_FEATURE_PARITY.md` | n.v.t. (document); review door de eigenaar staat open | — | matrix volledig; licentieregels vastgelegd; NIET GEVALIDEERD aanwezig |
| G0-2 | Architectuur en ADR | Bezig | `INDEXER_ENGINE_ARCHITECTURE.md` | n.v.t.; review staat open | — | alle onderdelen ontworpen; ADR met besluit op basis van gelezen MediaGuard-code |
| G0-3 | Dreigingsmodel | Bezig | `INDEXER_SECURITY_THREAT_MODEL.md` | n.v.t.; review staat open | — | 19 punten met scenario, maatregel, test, restrisico |
| G0-4 | Checklist en golfplanning | Bezig | `IMPLEMENTATION_CHECKLIST.md` | n.v.t.; review staat open | — | sporen zonder bestandsoverlap |
| L-1 | Licenties nalezen: Prowlarr, de definitieverzameling, Jackett (pariteit §5.2) | Niet gestart | aanvulling in `PROWLARR_FEATURE_PARITY.md` §5 | vindplaats en tekst van elk licentiebestand | besluit van de eigenaar over netwerktoegang voor het nalezen | per bron: licentie vastgesteld, verenigbaar ja/nee; onverenigbaar → uitgesloten |
| L-2 | Keuze afhankelijkheden voor YAML en HTML-selectoren (A open punt O-2) | Bezig | geen ADR; `apps/core/pyproject.toml` is ongewijzigd | er is geen afhankelijkheid toegevoegd: definities en HTML-selectie gebruiken alleen de standaardbibliotheek; het besluit is nog niet in `docs/adr/` vastgelegd | — | zuiver Python, vastgepind met hash; besluit vastgelegd vóór start van S3 |

## 4. Golf 1 — acht sporen

### 4.1 Wat elk spoor levert

| Spoor | Naam | Levert | Klasse (reden) |
|---|---|---|---|
| **S1** | Enginekern en veilige uitgang | adaptercontract, ophaallaag (adrescontrole per bron, vastpinnen, grenzen, doorverwijzingen, één XML-ingang), limiter, stroomonderbreker, foutklassen, gezondheid, redactie-uitbreiding, migratie voor `direct_indexers` en `indexer_breakers` | risicovol (veiligheidsgrens, migratie) |
| **S2** | Protocoladapters | `newznab`, `torznab`, `spotweb` (bestaande client achter het contract), `rss`, `http_json`, `http_xml`; categorietoewijzing; downloadresolutie met nep-releasecontrole | risicovol (omvang; ontleden van onvertrouwde invoer) |
| **S3** | Definities en Update Manager | schema van de veilige subset, lader, interpreter met budget, HTML-selectoren, adapter `definition`, herkomst, Update Manager (integriteit, fasen, quarantaine, terugval) | risicovol (onvertrouwde definities, nieuwe afhankelijkheden) |
| **S4** | Ontdekking en toegangsklassen | catalogus, classificatie K1–K8, workflow in 15 stappen, levenscyclus, onboarding-voorkeur, inbox-items (als gegevens; aansluiting op "Wacht op jou" in golf 2) | risicovol (beleid, geheimen-invoer) |
| **S5** | Scoring | 17 dimensies, categoriescores, krimp + Wilson-ondergrens, proefperiode, uitleg | normaal, tenzij de diff groot wordt |
| **S6** | Zoekorchestrator | 7 profielen, planner, adaptieve gelijktijdigheid, quotumbewust, id-koppeling, kringregels voor de feedketen | risicovol (kringen, uitputting) |
| **S7** | Migration Assistant | inventaris (alleen-lezen), koppelen, plan, 13 stappen, terugval, schaduwvergelijking | risicovol (overstap, terugval) |
| **S8** | Testlab | kwaadaardige indexersimulator, simulator voor N indexers, gedeelde vijandige vectoren, prestatieharnas, statische controles (SQL, XML-imports) | normaal (alleen tests en simulatoren) |

### 4.2 Onderdelen per spoor

| # | Onderdeel | Status | Implementatiebestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| S1-1 | Adaptercontract en typen | Bezig | `apps/core/mso/features/indexer_engine/{__init__,contract,errors}.py` | `apps/core/tests/unit/test_indexer_engine_contract.py` — CI-run 81, job `python` | A §4.1 | handtekeningen exact als A §4.1; `parse` aantoonbaar zuiver |
| S1-2 | Ophaallaag | Bezig | `apps/core/mso/features/indexer_engine/fetch.py`, `apps/core/mso/security.py` | `apps/core/tests/unit/test_indexer_engine_fetch.py`, `apps/core/tests/unit/test_indexer_adapters_security.py` — CI-run 81, job `python` | S1-1 | T §4.1–4.5, 4.8, 4.9 gedekt; tests `test_ie_sec_{ssrf,rebinding,redirects,xml,bombs,secrets}.py`, `test_ie_redaction.py`, `test_ie_fetch_limits.py` |
| S1-3 | Limiter, quotum, stroomonderbreker | Bezig | `apps/core/mso/features/indexer_engine/{ratelimit,breaker}.py` | `apps/core/tests/unit/test_indexer_engine_ratelimit.py`, `apps/core/tests/unit/test_indexer_engine_breaker.py` — CI-run 81, job `python` | S1-1 | F-15, F-16; `test_ie_ratelimit.py`, `test_ie_breaker.py`, `test_ie_sec_retries.py` |
| S1-4 | Gezondheid en capabilities als taken | Bezig | `apps/core/mso/features/indexer_engine/{health,api}.py` (geen eigen `settings.py`) | `apps/core/tests/unit/test_indexer_engine_api.py` — CI-run 81, job `python` | S1-2 | F-10, F-11, F-42; `test_ie_health.py`, `test_ie_capabilities.py` |
| S1-5 | Migratie | Bezig | `apps/core/mso/migrations/0700_indexer_engine.sql` | op- en neerwaartse migratie in `apps/core/tests/test_foundation.py` en `test_machine_key_restore.py` — CI-run 81, job `python` | — | alle kolommen uit A §8 voor `direct_indexers` + `indexer_breakers`; volledige `down`; bestaande rijen blijven werken |
| S2-1 | Bestaande client achter het contract | Bezig | `apps/core/mso/features/indexer_engine/adapters/{__init__,common,newznab,torznab,spotweb}.py` | `apps/core/tests/unit/test_indexer_adapters_protocols.py` — CI-run 81, job `python` | S1-1 (contract uit A §4.1) | gedrag gelijk aan nu; `test_ie_adapter_torznab.py` + bestaande `test_indexers_direct.py` groen |
| S2-2 | RSS, JSON, XML | Bezig | `apps/core/mso/features/indexer_engine/adapters/{rss,http_json,http_xml,html}.py` | `apps/core/tests/unit/test_indexer_adapters_protocols.py` — CI-run 81, job `python` | S1-1 | F-06, F-07; `test_ie_adapter_{rss,json,xml}.py`, `test_ie_rss.py` |
| S2-3 | Categorietoewijzing | Bezig | `apps/core/mso/features/indexer_engine/adapters/common.py`, `apps/core/mso/features/indexer_engine/contract.py` | `apps/core/tests/unit/test_indexer_adapters_protocols.py` — CI-run 81, job `python` | — | F-12; `test_ie_category_mapping.py` |
| S2-4 | Downloadresolutie | Bezig | `apps/core/mso/features/indexer_engine/adapters/common.py` (geen apart `download.py`) | `apps/core/tests/unit/test_indexer_adapters_security.py` — CI-run 81, job `python` | S1-1 | F-24, T §4.7; `test_ie_download_resolution.py`, `test_ie_sec_payloads.py` |
| S3-1 | Schema en lader | Bezig | `apps/core/mso/features/indexer_definitions/{__init__,parser}.py` | `apps/core/tests/unit/test_indexer_definitions_parser.py` — CI-run 81, job `python` | L-2 | onbekend veld = weigering; `test_ie_definitions_schema.py`, `test_ie_definitions_provenance.py` |
| S3-2 | Interpreter met budget | Bezig | `apps/core/mso/features/indexer_definitions/interpreter.py`, `apps/core/mso/features/indexer_engine/adapters/{definition,html}.py` | `apps/core/tests/unit/test_indexer_definitions_interpreter.py` — CI-run 81, job `python` | S3-1, S1-1 | F-04, F-08, T §4.6; `test_ie_definitions_{interpreter,html,hostile}.py`, `test_ie_sec_definitions.py` |
| S3-3 | Update Manager | Bezig | `apps/core/mso/features/indexer_definitions/{updater,api}.py`, `apps/core/mso/migrations/0710_indexer_definitions.sql` | `apps/core/tests/unit/test_indexer_definitions_updater.py`, `apps/core/tests/unit/test_indexer_definitions_api.py` — CI-run 81, job `python` | S3-1 | A §9, F-47, T §4.10; `test_ie_updates_{integrity,staging,rollback}.py` |
| S3-4 | Meegeleverde catalogus (begin: alleen zelfgeschreven voorbeelddefinities voor de simulatoren) | Bezig | `apps/core/mso/features/discovery/bundled.py`: 9 zelfgeschreven voorbeeldregels (clean-room, GPL-3.0-only, SHA-256 per regel) op gereserveerde `.example`-namen, één per protocolsoort (Newznab, Torznab, Spotweb, RSS) en per klasse K1–K6; sinds 1.7.2 ook zes echte open torrentbronnen (K1, eigen herkomstregel, adapter `torznab` of `definition`) met vijf eigen definities in `apps/core/mso/features/indexer_definitions/bundled.py` (pariteit §3.0). Niets uit Jackett of Prowlarr, geen K8 | `test_indexer_discovery_catalog.py` (herkomst, SHA-256, klassen, geen K8), `test_indexer_discovery_workflow.py` (voorbeeld wordt getoond, nooit beproefd of voorgesteld), `test_torrent_without_prowlarr.py` (echte regels, alles mock) — mock; CI-run: zie golfrapport 3A-plus | L-1 voor elke echte definitie | geen echte definitie zonder herkomstregel en verenigbare licentie |
| S4-1 | Catalogus en classificatie | Bezig | `apps/core/mso/features/discovery/{__init__,catalog,classify}.py`, `apps/core/mso/migrations/0720_discovery.sql`; de meegeleverde catalogus bevat alleen voorbeeldregels (S3-4) | `apps/core/tests/unit/test_indexer_discovery_catalog.py`, `apps/core/tests/unit/test_indexer_discovery_classify.py` — CI-run 81, job `python` | A §5.1–5.2 | F-09; precies één klasse per regel, bij twijfel de strengste; `test_ie_discovery_catalog.py`, `test_ie_discovery_classify.py` |
| S4-2 | Workflow en levenscyclus | Bezig | `apps/core/mso/features/discovery/{workflow,settings}.py` | `apps/core/tests/unit/test_indexer_discovery_workflow.py` — CI-run 81, job `python` | S4-1 | 15 stappen uit A §5.3; elke overgang een auditregel; `test_ie_discovery_workflow.py`, `test_ie_scopes.py` |
| S4-3 | Inbox-items en onboarding-voorkeur | Bezig | `apps/core/mso/features/discovery/{inbox,api}.py` | `apps/core/tests/unit/test_indexer_discovery_workflow.py`, `apps/core/tests/unit/test_indexer_autopilot_inbox.py` — CI-run 81, job `python` | S4-1 | A §5.4–5.5; K8 nooit te activeren; `test_ie_sec_policy.py`, `test_ie_discovery_inbox.py` |
| S5-1 | Dimensies en categoriescores | Bezig | `apps/core/mso/features/scoring/{__init__,dimensions,engine}.py` (geen migratie `0730`: scoring heeft geen eigen tabel) | `apps/core/tests/unit/test_indexer_scoring_dimensions.py` — CI-run 81, job `python` | A §6.1–6.2 | 17 dimensies, 8 categorieën + totaal; `test_ie_scoring_dimensions.py` |
| S5-2 | Intervallen | Bezig | `apps/core/mso/features/scoring/intervals.py` | `apps/core/tests/unit/test_indexer_scoring_intervals.py` — CI-run 81, job `python` | — | formule uit A §6.3; alleen standaardbibliotheek; `test_ie_scoring_intervals.py` (bekende waarden, randgevallen n=0, s=n) |
| S5-3 | Proefperiode | Bezig | `apps/core/mso/features/scoring/{trial,settings}.py` | `apps/core/tests/unit/test_indexer_scoring_trial.py` — CI-run 81, job `python` | S5-1 | A §6.4; `test_ie_scoring_trial.py` |
| S5-4 | Uitleg en leesroutes | Bezig | `apps/core/mso/features/scoring/{explain,api}.py` | `apps/core/tests/unit/test_indexer_scoring_explain.py`, `apps/core/tests/unit/test_indexer_scoring_api.py` — CI-run 81, job `python` | S5-1 | A §6.5; deterministisch; `test_ie_scoring_explain.py`, `test_ie_scoring_override.py` |
| S6-1 | Profielen en planner | Bezig | `apps/core/mso/features/search_orchestrator/{__init__,profiles,planner,settings,service,sources,models,cache,api}.py` | `apps/core/tests/unit/test_search_orchestrator_profiles.py`, `apps/core/tests/unit/test_search_orchestrator_support.py`, `apps/core/tests/unit/test_search_orchestrator_api.py` — CI-run 81, job `python` | A §7.1–7.2 | 7 profielen; bronnen per zoekvraag begrensd; `test_ie_orchestrator_profiles.py`, `test_ie_orchestrator_no_prowlarr.py` |
| S6-2 | Gelijktijdigheid en quotum | Bezig | `apps/core/mso/features/search_orchestrator/concurrency.py` | `apps/core/tests/unit/test_search_orchestrator_resilience.py` — CI-run 81, job `python` | S6-1 | A §7.3, T §4.11; `test_ie_sec_exhaustion.py` |
| S6-3 | Id-koppeling | Bezig | `apps/core/mso/features/search_orchestrator/matching.py` | `apps/core/tests/unit/test_search_orchestrator_matching.py` — CI-run 81, job `python` | — | F-21, A §7.4; `test_ie_id_matching.py` |
| S6-4 | Kringregels voor de feedketen | Bezig | `apps/core/mso/features/search_orchestrator/chain.py` | `apps/core/tests/unit/test_search_orchestrator_chain.py` — CI-run 81, job `python` | — | T §4.16; `test_ie_sec_cycles.py` |
| S7-1 | Inventaris en koppelen | Bezig | `apps/core/mso/features/prowlarr_migration/{__init__,inventory,plan}.py`, `apps/core/mso/migrations/0750_prowlarr_migration.sql` | `apps/core/tests/unit/test_prowlarr_migration_inventory.py` — CI-run 81, job `python` (Prowlarr is een mock) | A §11 | alleen lezen bij Prowlarr; geen geheim overgenomen; `test_ie_migration_inventory.py` |
| S7-2 | Stappen en terugval | Bezig | `apps/core/mso/features/prowlarr_migration/{steps,rollback,api}.py` | `apps/core/tests/unit/test_prowlarr_migration_flow.py` — CI-run 81, job `python` (Prowlarr is een mock) | S7-1 | 13 stappen; Prowlarr nooit verwijderd of gestopt; hervatten na onderbreking; `test_ie_migration_{steps,rollback,resume}.py` |
| S7-3 | Schaduwvergelijking | Bezig | `apps/core/mso/features/prowlarr_migration/shadow.py` | `apps/core/tests/unit/test_prowlarr_migration_flow.py` — CI-run 81, job `python` (mock) | S7-1 | verschilrapport per indexer en categorie; `test_ie_migration_shadow.py` |
| S8-1 | Kwaadaardige indexersimulator | Bezig | `apps/mocks/msomocks/indexer_lab.py` | `apps/core/tests/unit/test_indexer_testlab_lab.py` — CI-run 81, job `python` | T §4 | elk scenario uit T §4.1–4.7, 4.16, 4.17 oproepbaar |
| S8-2 | Simulator voor N indexers | Bezig | `apps/mocks/msomocks/indexer_farm.py` | `apps/core/tests/unit/test_indexer_testlab_farm.py` — CI-run 81, job `python` | A §15.3 | 10/50/100/250/500 met instelbaar gedrag |
| S8-3 | Gedeelde vijandige vectoren | Bezig | `tests/vectoren/ie/` (gzip, html, json, nzb, torrent, xml, yaml), `apps/mocks/msomocks/indexer_vectors.py` | `apps/core/tests/unit/test_indexer_testlab_vectoren.py` — CI-run 81, job `python` | — | per formaat (XML, JSON, HTML, YAML, .torrent, NZB) minstens de gevallen uit T §4.4–4.7 |
| S8-4 | Prestatieharnas | Bezig | `tests/stack/ie_prestatie.py` | `apps/core/tests/unit/test_indexer_testlab_prestatie.py` — CI-run 81, job `python`; meting: `docs/test-evidence/ie-prestatie.md` (lokaal, gesimuleerd) | S8-2 | legt p50/p95, piekgeheugen, uitgaande verzoeken vast in `docs/test-evidence/` |
| S8-5 | Statische controles | Bezig | `apps/core/tests/unit/test_indexer_testlab_statisch.py` | `apps/core/tests/unit/test_indexer_testlab_statisch.py` — CI-run 81, job `python` | — | geen samengestelde SQL en geen eigen XML-parser in de nieuwe mappen |

### 4.3 Eigendom van bestanden in golf 1 (bindend)

| Spoor | Schrijft uitsluitend in | Migratieblok | Testbestanden |
|---|---|---|---|
| S1 | `features/indexer_engine/` (behalve `adapters/`), `mso/security.py` | `0700`–`0709` | `test_ie_sec_{ssrf,rebinding,redirects,xml,bombs,secrets,retries}.py`, `test_ie_{redaction,fetch_limits,ratelimit,breaker,health,capabilities}.py` |
| S2 | `features/indexer_engine/adapters/` (behalve `definition.py`) | geen | `test_ie_adapter_*.py`, `test_ie_{rss,category_mapping,download_resolution}.py`, `test_ie_sec_payloads.py` |
| S3 | `features/indexer_definitions/`, `features/indexer_engine/adapters/definition.py`, `apps/core/pyproject.toml` | `0710`–`0719` | `test_ie_definitions_*.py`, `test_ie_updates_*.py`, `test_ie_sec_definitions.py` |
| S4 | `features/discovery/` | `0720`–`0729` | `test_ie_discovery_*.py`, `test_ie_scopes.py`, `test_ie_sec_policy.py` |
| S5 | `features/scoring/` | `0730`–`0739` | `test_ie_scoring_*.py` |
| S6 | `features/search_orchestrator/` | `0740`–`0749` (alleen indien nodig) | `test_ie_orchestrator_*.py`, `test_ie_id_matching.py`, `test_ie_sec_{exhaustion,cycles}.py` |
| S7 | `features/prowlarr_migration/` | `0750`–`0759` | `test_ie_migration_*.py` |
| S8 | `apps/mocks/msomocks/indexer_*.py`, `tests/vectoren/ie/`, `tests/stack/ie_prestatie.py` | geen | `test_ie_static.py`, `test_ie_sec_sqli.py` |

**In golf 1 door geen enkel spoor aan te raken:** `features/search/`, `features/indexers/`,
`features/newznab_server/`, `features/automation/`, `features/overview/`, `features/costs/`, `features/recovery/`,
`features/mediaguard/`, `connectors/`, `mso/app.py`, `mso/changes.py`, `mso/jobs.py`, `mso/vault.py`,
`apps/core/tests/conftest.py`, `apps/web/`, `deploy/`, `.forgejo/`, `CHANGELOG.md`, `docs/MIGRATION.md`,
`ARCHITECTURE.md`, `SECURITY.md`, `INTEGRATION_MEDIAGUARD.md`.

Waarom dit zonder botsingen kan:

- `mso/app.py` vindt modules onder `mso.features` vanzelf (`iter_feature_modules`); een nieuw pakket vraagt geen
  centrale registratie.
- Instellingen staan per pakket in een eigen `settings.py` (bestaand patroon, `features/search/settings.py`).
- Migraties hebben een eigen nummerblok per spoor. Een migratie in golf 1 verwijst alleen naar tabellen die op de
  basiscommit bestaan of in het eigen blok staan; verwijzingen tussen blokken zijn gewone tekstsleutels en worden,
  waar nuttig, in golf 2 een echte verwijzing.
- Elk spoor heeft eigen testbestanden en een eigen hulpbestand (`ie_support_<spoor>.py`); `conftest.py` blijft dicht.
- De sporen bouwen tegen het contract uit A §4.1, niet tegen elkaars code. S2, S3 en S6 gebruiken tot de merge van
  S1 een lokale testdubbel van `ctx.fetch`.

**Eén bekend gedeeld bestand:** `docs/openapi/media-source-optimizer.openapi.json` (bewaakt door
`test_openapi_export.py`). Sporen met nieuwe routes (S3, S4, S5, S7) genereren het bestand opnieuw. Het wordt nooit
met de hand samengevoegd: de orchestrator merget de sporen één voor één en het volgende spoor genereert het na zijn
rebase opnieuw.

### 4.4 Werkverdeling: worktrees en volgorde van mergen

| Spoor | Worktree (onder de ketenmap) | Branch | Kan starten | Merge-volgorde |
|---|---|---|---|---|
| S1 | `wt-g1-s1-kern` | `feat/prowlarr-vervanging-g1-s1-kern` | direct | 1 |
| S8 | `wt-g1-s8-testlab` | `feat/prowlarr-vervanging-g1-s8-testlab` | direct | 2 |
| S2 | `wt-g1-s2-adapters` | `feat/prowlarr-vervanging-g1-s2-adapters` | direct | 3 |
| S5 | `wt-g1-s5-scoring` | `feat/prowlarr-vervanging-g1-s5-scoring` | direct | 4 |
| S6 | `wt-g1-s6-orchestrator` | `feat/prowlarr-vervanging-g1-s6-orchestrator` | direct | 5 |
| S4 | `wt-g1-s4-ontdekking` | `feat/prowlarr-vervanging-g1-s4-ontdekking` | direct | 6 |
| S3 | `wt-g1-s3-definities` | `feat/prowlarr-vervanging-g1-s3-definities` | na besluit L-2 | 7 |
| S7 | `wt-g1-s7-overstap` | `feat/prowlarr-vervanging-g1-s7-overstap` | direct | 8 |

Alle acht kunnen tegelijk lopen (S3 zodra L-2 besloten is). De volgorde geldt alleen voor het mergen: eerst de kern
en het testlab, zodat de latere sporen bij hun rebase hun testdubbel door de echte ophaallaag en de echte simulator
kunnen vervangen. De basisbranch en het moment van mergen bepaalt de orchestrator.

## 5. Golf 2 — aansluiten

Vier sporen, elk in eigen bestaande mappen, dus opnieuw zonder overlap. Eén optioneel spoor.

| # | Onderdeel | Status | Implementatiebestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| G2-A | Zoekdienst en feeds aansluiten | Bezig | `apps/core/mso/features/search/{native,service,settings,models}.py`, `apps/core/mso/features/recovery/{result,candidates,fallback,api}.py`, `apps/core/mso/features/overview/api.py`. `backups.py` hoefde niet te wijzigen (de dump bevat de hele database, zie O-9); de hersteltest is `apps/core/tests/test_backup_indexer_tables.py` (golf 3A-plus), niet `test_ie_backup_restore.py` | `apps/core/tests/unit/test_native_wiring.py` — CI-run 81, job `python` (bronnen zijn mocks) | S1, S2, S3, S5, S6 | F-20, F-23, F-17; zoeken en feeds werken met Prowlarr uit; bestaande zoek- en feedtests groen; `test_ie_feed_filters.py`, `test_ie_history_view.py`, `test_ie_bulk.py` |
| G2-B | Autopilot-onderhoud en inbox | Bezig | eigen pakket `apps/core/mso/features/indexer_autopilot/` (in plaats van uitbreiding van `automation/`), `apps/core/mso/migrations/0760_indexer_autopilot.sql` | `apps/core/tests/unit/test_indexer_autopilot_db.py`, `apps/core/tests/unit/test_indexer_autopilot_engine.py`, `apps/core/tests/unit/test_indexer_autopilot_inbox.py`, `apps/core/tests/unit/test_indexer_autopilot_policy.py` — CI-run 81, job `python` | S1, S4, S5 | A §12, T §4.15, 4.19; `test_calm_inbox.py` uitgebreid, `test_ie_sec_authz.py`, `test_ie_autopilot_indexers.py` |
| G2-C | Free-first | Bezig | eigen pakket `apps/core/mso/features/indexer_costs/`, `apps/core/mso/migrations/0770_indexer_costs.sql` | `apps/core/tests/unit/test_indexer_costs_api.py`, `apps/core/tests/unit/test_indexer_costs_engine.py`, `apps/core/tests/unit/test_indexer_costs_http.py` — CI-run 81, job `python` | S4, S5 | A §13; toegangsklasse vervangt `is_free_source`; indexer- en providerkosten gescheiden; `test_costs_free.py` aangepast, `test_ie_costs_freefirst.py` |
| G2-D | UI (Peil) | Bezig | `apps/web/components/mso/indexers/beheer/{autopilot,beheer,migratie,ontdekking,prestaties}.tsx`, `apps/web/components/mso/overview/indexer-stats.tsx`, `apps/web/lib/api/indexerbeheer.ts`, `apps/web/lib/i18n/messages/nl/indexerbeheer.ts`, `apps/web/app/setup/page.tsx` | `apps/web/tests/unit/indexerbeheer.test.tsx` (18 tests, antwoorden in de vorm van de kern) — CI-run 81, job `web`. De bestaande schermproef (Playwright, job `e2e`) opent de twee indexerschermen en het overzicht; er is **geen** browsertest die de nieuwe handelingen doorloopt | routes van S3, S4, S5, S7 | A §14, T §4.13; alleen Peil-onderdelen; Nederlandse teksten; `test_ie_sec_xss` (web + Playwright) |
| G2-E (optioneel, P2) | Alleen-lezen compat-deel van de Prowlarr-API | Niet gestart | geen | — (geen aangetoonde behoefte) | G2-A; aangetoonde behoefte | F-49; elke schrijfroute weigert; standaard uit; `test_ie_compat_readonly.py` |

Ook in golf 2 voorzien: `backups.py` met de indeling van de nieuwe tabellen (A §8). Uitkomst (golf 3A-plus, O-9): geen
wijziging nodig, de dump bevat de hele database; de hersteltest is `apps/core/tests/test_backup_indexer_tables.py`.

## 6. Golf 3 — proeven over het geheel en afronding

| # | Onderdeel | Status | Implementatiebestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| G3-1 | Pariteitsproef | Niet gestart | geen: `tests/stack/ie_pariteit.py` bestaat niet | — | golf 2 | native levert minstens de releases van de Prowlarr-simulator voor film, serie, anime, id-zoeken en RSS |
| G3-2 | Verse installatie zonder Prowlarr | Bezig | `apps/core/tests/unit/test_prowlarr_replacement_e2e.py` proef (a), op kernniveau: `search.native_engine` staat standaard aan; ontdekking → proef → actief → zoeken → beide feeds, zonder Prowlarr-koppeling. **Mock**: indexers zijn simulators in het testproces. Verzending en de teststack (`tests/stack`) zijn niet doorlopen | pytest met PostgreSQL, job `python`; CI-run: zie golfrapport 3A-plus | golf 2 | setup → K1-bron via ontdekking → zoeken → feed → verzending, zonder Prowlarr-koppeling |
| G3-3 | MediaGuard-contractproef | Bezig | `apps/core/tests/unit/test_prowlarr_replacement_e2e.py` proef (b), op kernniveau: een testclient met de User-Agent van Sonarr/Radarr en de afnemerssleutel bevraagt de feeds; herstelzoekopdracht levert `recovery_result` met `decision_owner=mediaguard`; de kringregel weigert vóór er een bron bevraagd is. **Mock**: geen MediaGuard-kern, geen Sonarr of Radarr. `tests/stack/mediaguard_contract.py` is niet uitgebreid | pytest met PostgreSQL, job `python`; de bestaande contractproef (nep-Radarr) blijft apart; CI-run: zie golfrapport 3A-plus | golf 2 | gepinde MediaGuard-kern in stand `direct` zet de twee MSO-regels in nep-Sonarr/-Radarr; de test van de indexer in de fork lukt; MSO schrijft niets in de forks (`test_ie_no_arr_writes.py`) |
| G3-4 | Overstapproef met terugval | Bezig | `apps/core/tests/unit/test_prowlarr_replacement_e2e.py` proef (c), op kernniveau: 13 stappen tegen een **mock**-Prowlarr met proef en schaduwvergelijking via de eigen engine tegen simulators, echte back-up (PostgreSQL), daarna volledige terugval naar de begintoestand; de mock-Prowlarr is alleen gelezen. `tests/stack/ie_overstap.py` bestaat niet | pytest met PostgreSQL, job `python`; CI-run: zie golfrapport 3A-plus | S7, golf 2 | 13 stappen tegen de simulatoren; terugval herstelt de begintoestand; Prowlarr-simulator ongemoeid buiten MSO's eigen registratie |
| G3-5 | Prestatieproef | Bezig | `docs/test-evidence/ie-prestatie.{json,md}`, `PERFORMANCE_RESULTS.md` | lokaal: `nice -n 19 python tests/stack/ie_prestatie.py` met 10/50/100/250/500 gesimuleerde indexers (mock-farm). De proef meet een referentie-uitwaaiering, **niet** de engine; geheugen van de worker en databasegrootte zijn niet gemeten | S8-4, golf 2 | gemeten waarden voor 10/50/100/250/500 naast de streefwaarden uit A §15.1; afwijking verklaard |
| G3-6 | Image en manifest | Niet gestart | `deploy/` is ongewijzigd; er is geen meegeleverde catalogus | de bestaande image- en upgradeproeven zijn groen (CI-run 81, jobs `images`, `allinone`, `stack`) | G3-5 | meegeleverde catalogus met herkomst- en licentiebestand in de image; upgrade vanaf de vorige versie met terugval |
| G3-7 | Documentatie | Bezig | `AUTONOMOUS_INDEXER_DISCOVERY.md`, `MEDIAGUARD_NATIVE_INTEGRATION.md`, `PROWLARR_MIGRATION_GUIDE.md`, `PERFORMANCE_RESULTS.md`, `TEST_RESULTS.md`, `CHANGELOG.md`, deze checklist. `ARCHITECTURE.md`, `SECURITY.md`, `docs/USER_GUIDE.md`, `docs/MIGRATION.md`, `README.md` zijn nog niet bijgewerkt; `SECURITY_AUDIT.md` (golf 3B) vat de audit N5 samen | n.v.t. (documenten) | alles hierboven | documenten beschrijven wat gebouwd en getest is; de gewijzigde interface MSO↔MediaGuard staat in het projectoverzicht (integratie-reviewer) |

G3-1, G3-2 en G3-4 kunnen naast elkaar worden geschreven (eigen bestanden); het draaien gaat één voor één via het
testslot.

### Golf 3B, ronde 2 — herstel van de audit N5 (9 dec 2026)

| Punt | Status | Implementatiebestanden | Testbewijs (CI, job `python`; bronnen zijn mocks) |
|---|---|---|---|
| B1 regexkeuring | Bezig | `indexer_definitions/parser.py` | `test_indexer_definitions_parser.py` |
| B2 toegangsklasse opgeslagen en toegepast | Bezig | `indexers/registry.py`, `indexers/api.py`, `indexer_engine/health.py`, `discovery/workflow.py`, `prowlarr_migration/steps.py` | `test_indexer_access_class.py` |
| N1 `::` | Bezig | `mso/security.py` | `test_indexer_access_class.py` |
| N2 adapterkeuze via het productpad | Bezig | `indexers/registry.py`, `indexers/api.py`, `search_orchestrator/sources.py` | `test_indexer_access_class.py`. Alle acht adapters zijn via `registry.save` en de API te koppelen; de veldtoewijzing van `http_json`, `http_xml` en `html` staat in `caps.mapping`. **Niet**: een inloggeheim voor deze adapters via het productpad (alleen `api_key` wordt opgeslagen), een scherm in de web-UI, en automatisch aanmaken door de ontdekking van iets anders dan een Newznab-achtige bron |
| N3 kanarie | Bezig | `indexer_definitions/updater.py`, `indexer_engine/adapters/definition.py`, `search_orchestrator/sources.py` | `test_indexer_definitions_updater.py`. De zoekdienst meldt uitkomsten aan de Update Manager; één op de tien bindingen gebruikt de kanarie |
| N4 autopilot-hints in de planner | Bezig | `search_orchestrator/{sources,planner,models}.py`, `search/native.py` | `test_search_orchestrator_profiles.py` |
| N5 downloadcontrole definitie-adapter | Bezig | `indexer_engine/adapters/{common,definition}.py` | `test_indexer_definitions_interpreter.py` |
| N6 SQL-injectietest en toewijzing | Bezig | `INDEXER_SECURITY_THREAT_MODEL.md` §5a | `test_indexer_security_sqli.py` |
| N10 uitzetten/terugzetten | Bezig | `discovery/workflow.py` | `test_indexer_discovery_workflow.py` |
| N11 voorbeelden buiten de tellingen | Bezig | `discovery/api.py` | `test_indexer_discovery_workflow.py`. De web-UI toont het aparte aantal voorbeelden nog niet |
| N12 documenten, kringimport | Bezig | deze checklist, `TEST_RESULTS.md`, `indexer_definitions/__init__.py` | — |
| N7, N8, N9, `StateStore`-vergrendeling, UI voor definitierondes | Niet gestart | — | buiten de opdracht van ronde 2 |

Paden in deze tabel zijn relatief aan `apps/core/mso/features/` (code) en `apps/core/tests/unit/` (tests).

### Golf 3B, ronde 2b — slot van de audit N5 (9 dec 2026)

| Punt | Status | Implementatiebestanden | Testbewijs |
|---|---|---|---|
| R2-1 proef, gezondheidscontrole, caps en zoeken van publieke bronnen via de engine | Bezig | `indexers/registry.py`, `indexers/api.py`, `indexer_engine/health.py`, `indexer_engine/adapters/newznab.py`, `discovery/workflow.py`, `search/native.py` | `test_indexer_access_class.py`; mutatieproef van N5: 6 van 6 mutaties gevangen (PostgreSQL 16) |

Eindcommit `cc5dd8c`, CI-run 87 (volledige set, 9 van 9 jobs `success`), oordeel N5: `DOORLATEN`. Het overzicht van de
hele audit, de open kleine punten (N7, N8, N9, R2-2 t/m R2-6, K-1 t/m K-3) en wat niet gevalideerd is, staat in
`SECURITY_AUDIT.md`. Sinds `cc5dd8c` gebruikt alleen een K7-rij in Newznab-vorm nog de directe client; de laatste zin
van O-10 geldt dus alleen nog voor K7.

## 7. Poorten

| Poort | Tussen | Voorwaarde |
|---|---|---|
| P-0 | golf 0 → 1 | de vier documenten gemerged; open punten met besluit of bewust uitgesteld |
| P-1 | golf 1 → 2 | acht sporen gemerged met groene CI; alle tests uit T §5 voor S1–S8 aanwezig |
| P-2 | golf 2 → 3 | zoeken en feeds werken met Prowlarr uit (bewijs uit G2-A) |
| P-3 | golf 3 → vrijgave | G3-1 t/m G3-5 met bewijs; documentatie bijgewerkt; de bestaande poort P-INSTALLATIE blijft apart gelden |

## 8. NIET GEVALIDEERD

- Niets is gecontroleerd tegen een echte NAS, Emby, MediaGuard, Sonarr/Radarr, Prowlarr, indexer, provider of
  account. Elke externe dienst in de tests is een simulator (mock).
- Van de proeven over het geheel uit golf 3 bestaat G3-1 (pariteit) niet; G3-2, G3-3 en G3-4 bestaan alleen op
  kernniveau met simulators (`test_prowlarr_replacement_e2e.py`), niet als stackproef. Dat de onderdelen samen een volledige vervanging vormen, is dus niet
  aangetoond; alleen de onderdelen afzonderlijk en hun aansluiting in unit- en databasetests.
- De nieuwe onderdelen in de web-UI hebben unittests en vallen onder de bestaande schermproef (opmaak,
  toegankelijkheid); geen browsertest doorloopt de nieuwe handelingen.
- De prestatiemeting (G3-5) meet een referentie-uitwaaiering tegen de mock-farm, niet de engine zelf.
- Gegevensherstel: `backups.py` is ongewijzigd omdat de dump de hele database bevat (O-9); de 14 nieuwe tabellen zijn
  gedekt door `apps/core/tests/test_backup_indexer_tables.py` tegen de PostgreSQL van de testomgeving, niet op een NAS.
- De testnamen in de kolom Acceptatiecriteria (`test_ie_*`) zijn de voornemens uit fase 0; de werkelijke
  testbestanden staan in de kolom Testbewijs. Of elke verplichte beveiligingstest uit T §5 daarin een tegenhanger
  heeft, is niet punt voor punt nagelopen; dat hoort bij de audit in golf 3B.
- Geen enkel onderdeel is door een reviewer beoordeeld in deze golf.

**Open punten voor de eigenaar**

| # | Punt | Aanbeveling |
|---|---|---|
| L-1 | Licenties nalezen (wijkt mogelijk af van de aanname in de opdracht) | vóór S3-4 afhandelen |
| L-2 | Afhankelijkheden voor YAML en HTML | zuiver Python, vastgepind met hash |
| O-3 | Eén feed per protocol of ook per bereik | één per protocol; herzien na G3-3 |
| O-5 | Achtergebleven `(Prowlarr)`-indexers in de forks na de overstap | handeling van de eigenaar met instructie; hulp in MediaGuard als aparte taak |
| O-6 | De acht nieuwe routergroepen staan niet in de OpenAPI-export (`include_in_schema=False`). Opnemen brengt ruim dertig schrijfroutes onder de contractregel dat elke schrijfroute in het schema `Idempotency-Key` eist | eerst `Idempotency-Key` op die routes bouwen, dan pas opnemen; geen uitzonderingen in de contracttest |
| O-7 | Het vinkje in de setup zet alleen de twee schakelaars; de modus blijft `advies` en `indexers.onboarding_preference` wordt niet gezet | zo laten: zelf handelen vraagt een bewuste keuze op het indexerscherm |
| O-8 | De meegeleverde catalogus bevat alleen voorbeeldregels op gereserveerde namen (S3-4); een verse installatie toont de klassen maar ontdekt nog geen echte bron. Echte bronnen komen uit een catalogus van de beheerder of een vertrouwd kanaal | echte regels pas na L-1, elk met eigen herkomstregel |
| O-9 | Afgehandeld in golf 3A-plus: de dump bevat de hele database, dus ook de 14 tabellen van 0700–0770 (geen ervan staat in `REFETCHABLE`, geen ervan bevat een geheim); `apps/core/tests/test_backup_indexer_tables.py` vult ze alle 14, maakt een back-up, wist ze en zet ze exact terug (echte PostgreSQL) | geen; op een echte NAS niet gevalideerd |
| O-10 | Sinds golf 3A-plus staat `search.native_engine` standaard aan. De engine wijkt bewust af van de directe client: één verzoek per upstream-adres per zoekvraag, zoekcache van 5 minuten, HTTP 5xx als `unavailable`, samenvoegen op titel plus exacte grootte, geen `X-MSO-Trace` naar vreemde indexers. De gezondheidstest van de ontdekking en de schaduwvergelijking van de overstap gebruiken nog de directe Newznab-client (niet Prowlarr) | zo laten; bij een probleem zet een beheerder de instelling uit en loopt alles weer via de directe client |
| O-11 | Proeven (a)–(d) draaien op kernniveau met simulators in het testproces; de stackproeven `tests/stack/ie_pariteit.py` en `ie_overstap.py` en de uitbreiding van de MediaGuard-contractproef bestaan niet (G3-1 t/m G3-4) | in golf 3B of later als aparte taak, via de externe CI |

## 9. Open besluiten

De punten O-6 tot en met O-9 hierboven zijn open keuzes zonder blokkade voor deze golf. O-6 is de reden dat
`docs/openapi/media-source-optimizer.openapi.json` in golf 3A ongewijzigd is.
