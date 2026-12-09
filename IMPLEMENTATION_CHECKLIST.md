# Uitvoeringschecklist — Prowlarr-vervanging in MSO

**Status: Bezig** (Fase 0, bindend; alleen de vier ontwerpdocumenten zijn geschreven, er is geen code gewijzigd en
niets gedraaid).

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

| # | Onderdeel | Status | Beoogde bestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| G0-1 | Functiepariteit en licentie-audit | Bezig | `PROWLARR_FEATURE_PARITY.md` | n.v.t. (document); review door de eigenaar staat open | — | matrix volledig; licentieregels vastgelegd; NIET GEVALIDEERD aanwezig |
| G0-2 | Architectuur en ADR | Bezig | `INDEXER_ENGINE_ARCHITECTURE.md` | n.v.t.; review staat open | — | alle onderdelen ontworpen; ADR met besluit op basis van gelezen MediaGuard-code |
| G0-3 | Dreigingsmodel | Bezig | `INDEXER_SECURITY_THREAT_MODEL.md` | n.v.t.; review staat open | — | 19 punten met scenario, maatregel, test, restrisico |
| G0-4 | Checklist en golfplanning | Bezig | `IMPLEMENTATION_CHECKLIST.md` | n.v.t.; review staat open | — | sporen zonder bestandsoverlap |
| L-1 | Licenties nalezen: Prowlarr, de definitieverzameling, Jackett (pariteit §5.2) | Niet gestart | aanvulling in `PROWLARR_FEATURE_PARITY.md` §5 | vindplaats en tekst van elk licentiebestand | besluit van de eigenaar over netwerktoegang voor het nalezen | per bron: licentie vastgesteld, verenigbaar ja/nee; onverenigbaar → uitgesloten |
| L-2 | Keuze afhankelijkheden voor YAML en HTML-selectoren (A open punt O-2) | Niet gestart | besluit in `docs/adr/` | — | — | zuiver Python, vastgepind met hash; besluit vastgelegd vóór start van S3 |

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

| # | Onderdeel | Status | Beoogde bestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| S1-1 | Adaptercontract en typen | Niet gestart | `apps/core/mso/features/indexer_engine/{__init__,contract,errors}.py` | — | A §4.1 | handtekeningen exact als A §4.1; `parse` aantoonbaar zuiver |
| S1-2 | Ophaallaag | Niet gestart | `…/indexer_engine/fetch.py`; `apps/core/mso/security.py` (alleen adresbeleid en redactiepatronen) | — | S1-1 | T §4.1–4.5, 4.8, 4.9 gedekt; tests `test_ie_sec_{ssrf,rebinding,redirects,xml,bombs,secrets}.py`, `test_ie_redaction.py`, `test_ie_fetch_limits.py` |
| S1-3 | Limiter, quotum, stroomonderbreker | Niet gestart | `…/indexer_engine/{ratelimit,breaker}.py` | — | S1-1 | F-15, F-16; `test_ie_ratelimit.py`, `test_ie_breaker.py`, `test_ie_sec_retries.py` |
| S1-4 | Gezondheid en capabilities als taken | Niet gestart | `…/indexer_engine/{health,settings}.py` | — | S1-2 | F-10, F-11, F-42; `test_ie_health.py`, `test_ie_capabilities.py` |
| S1-5 | Migratie | Niet gestart | `apps/core/mso/migrations/0700_indexer_engine.sql` | — | — | alle kolommen uit A §8 voor `direct_indexers` + `indexer_breakers`; volledige `down`; bestaande rijen blijven werken |
| S2-1 | Bestaande client achter het contract | Niet gestart | `…/indexer_engine/adapters/{__init__,newznab,torznab,spotweb}.py` (importeert `features/indexers/newznab_client.py`, wijzigt het niet) | — | S1-1 (contract uit A §4.1) | gedrag gelijk aan nu; `test_ie_adapter_torznab.py` + bestaande `test_indexers_direct.py` groen |
| S2-2 | RSS, JSON, XML | Niet gestart | `…/adapters/{rss,http_json,http_xml,paths}.py` | — | S1-1 | F-06, F-07; `test_ie_adapter_{rss,json,xml}.py`, `test_ie_rss.py` |
| S2-3 | Categorietoewijzing | Niet gestart | `…/adapters/categories.py` | — | — | F-12; `test_ie_category_mapping.py` |
| S2-4 | Downloadresolutie | Niet gestart | `…/adapters/download.py` | — | S1-1 | F-24, T §4.7; `test_ie_download_resolution.py`, `test_ie_sec_payloads.py` |
| S3-1 | Schema en lader | Niet gestart | `apps/core/mso/features/indexer_definitions/{__init__,schema,loader,provenance}.py`; `apps/core/pyproject.toml` (alleen de nieuwe afhankelijkheden) | — | L-2 | onbekend veld = weigering; `test_ie_definitions_schema.py`, `test_ie_definitions_provenance.py` |
| S3-2 | Interpreter met budget | Niet gestart | `…/indexer_definitions/{interpreter,htmlsel,filters}.py`; `…/indexer_engine/adapters/definition.py` | — | S3-1, S1-1 | F-04, F-08, T §4.6; `test_ie_definitions_{interpreter,html,hostile}.py`, `test_ie_sec_definitions.py` |
| S3-3 | Update Manager | Niet gestart | `…/indexer_definitions/{updates,settings,api}.py`; `apps/core/mso/migrations/0710_indexer_definitions.sql` | — | S3-1 | A §9, F-47, T §4.10; `test_ie_updates_{integrity,staging,rollback}.py` |
| S3-4 | Meegeleverde catalogus (begin: alleen zelfgeschreven voorbeelddefinities voor de simulatoren) | Niet gestart | `apps/core/mso/features/indexer_definitions/bundled/` | — | L-1 voor elke echte definitie | geen echte definitie zonder herkomstregel en verenigbare licentie |
| S4-1 | Catalogus en classificatie | Niet gestart | `apps/core/mso/features/discovery/{__init__,catalog,classify}.py`; `apps/core/mso/migrations/0720_discovery.sql` | — | A §5.1–5.2 | F-09; precies één klasse per regel, bij twijfel de strengste; `test_ie_discovery_catalog.py`, `test_ie_discovery_classify.py` |
| S4-2 | Workflow en levenscyclus | Niet gestart | `…/discovery/{workflow,settings}.py` | — | S4-1 | 15 stappen uit A §5.3; elke overgang een auditregel; `test_ie_discovery_workflow.py`, `test_ie_scopes.py` |
| S4-3 | Inbox-items en onboarding-voorkeur | Niet gestart | `…/discovery/{inbox,api}.py` | — | S4-1 | A §5.4–5.5; K8 nooit te activeren; `test_ie_sec_policy.py`, `test_ie_discovery_inbox.py` |
| S5-1 | Dimensies en categoriescores | Niet gestart | `apps/core/mso/features/scoring/{__init__,dimensions}.py`; `apps/core/mso/migrations/0730_scoring.sql` | — | A §6.1–6.2 | 17 dimensies, 8 categorieën + totaal; `test_ie_scoring_dimensions.py` |
| S5-2 | Intervallen | Niet gestart | `…/scoring/intervals.py` | — | — | formule uit A §6.3; alleen standaardbibliotheek; `test_ie_scoring_intervals.py` (bekende waarden, randgevallen n=0, s=n) |
| S5-3 | Proefperiode | Niet gestart | `…/scoring/{trial,settings}.py` | — | S5-1 | A §6.4; `test_ie_scoring_trial.py` |
| S5-4 | Uitleg en leesroutes | Niet gestart | `…/scoring/{explain,api}.py` | — | S5-1 | A §6.5; deterministisch; `test_ie_scoring_explain.py`, `test_ie_scoring_override.py` |
| S6-1 | Profielen en planner | Niet gestart | `apps/core/mso/features/search_orchestrator/{__init__,profiles,planner,settings}.py` | — | A §7.1–7.2 | 7 profielen; bronnen per zoekvraag begrensd; `test_ie_orchestrator_profiles.py`, `test_ie_orchestrator_no_prowlarr.py` |
| S6-2 | Gelijktijdigheid en quotum | Niet gestart | `…/search_orchestrator/concurrency.py` | — | S6-1 | A §7.3, T §4.11; `test_ie_sec_exhaustion.py` |
| S6-3 | Id-koppeling | Niet gestart | `…/search_orchestrator/matching.py` | — | — | F-21, A §7.4; `test_ie_id_matching.py` |
| S6-4 | Kringregels voor de feedketen | Niet gestart | `…/search_orchestrator/chain.py` | — | — | T §4.16; `test_ie_sec_cycles.py` |
| S7-1 | Inventaris en koppelen | Niet gestart | `apps/core/mso/features/prowlarr_migration/{__init__,inventory,plan}.py`; `apps/core/mso/migrations/0750_prowlarr_migration.sql` | — | A §11 | alleen lezen bij Prowlarr; geen geheim overgenomen; `test_ie_migration_inventory.py` |
| S7-2 | Stappen en terugval | Niet gestart | `…/prowlarr_migration/{steps,rollback,api,settings}.py` | — | S7-1 | 13 stappen; Prowlarr nooit verwijderd of gestopt; hervatten na onderbreking; `test_ie_migration_{steps,rollback,resume}.py` |
| S7-3 | Schaduwvergelijking | Niet gestart | `…/prowlarr_migration/shadow.py` | — | S7-1 | verschilrapport per indexer en categorie; `test_ie_migration_shadow.py` |
| S8-1 | Kwaadaardige indexersimulator | Niet gestart | `apps/mocks/msomocks/indexer_lab.py` | — | T §4 | elk scenario uit T §4.1–4.7, 4.16, 4.17 oproepbaar |
| S8-2 | Simulator voor N indexers | Niet gestart | `apps/mocks/msomocks/indexer_farm.py` | — | A §15.3 | 10/50/100/250/500 met instelbaar gedrag |
| S8-3 | Gedeelde vijandige vectoren | Niet gestart | `tests/vectoren/ie/` | — | — | per formaat (XML, JSON, HTML, YAML, .torrent, NZB) minstens de gevallen uit T §4.4–4.7 |
| S8-4 | Prestatieharnas | Niet gestart | `tests/stack/ie_prestatie.py` | — | S8-2 | legt p50/p95, piekgeheugen, uitgaande verzoeken vast in `docs/test-evidence/` |
| S8-5 | Statische controles | Niet gestart | `apps/core/tests/test_ie_static.py`, `apps/core/tests/test_ie_sec_sqli.py` | — | — | geen samengestelde SQL en geen eigen XML-parser in de nieuwe mappen |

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

| # | Onderdeel | Status | Beoogde bestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| G2-A | Zoekdienst en feeds aansluiten | Niet gestart | `features/search/{service,settings}.py`, `features/indexers/{registry,reliability,api}.py`, `features/newznab_server/{api,readiness}.py` | — | S1, S2, S3, S5, S6 | F-20, F-23, F-17; zoeken en feeds werken met Prowlarr uit; bestaande zoek- en feedtests groen; `test_ie_feed_filters.py`, `test_ie_history_view.py`, `test_ie_bulk.py` |
| G2-B | Autopilot-onderhoud en inbox | Niet gestart | `features/automation/{evaluators,engine,__init__}.py`, `features/overview/{autopilot,goals}.py` | — | S1, S4, S5 | A §12, T §4.15, 4.19; `test_calm_inbox.py` uitgebreid, `test_ie_sec_authz.py`, `test_ie_autopilot_indexers.py` |
| G2-C | Free-first | Niet gestart | `features/costs/{imports,analysis,api}.py` | — | S4, S5 | A §13; toegangsklasse vervangt `is_free_source`; indexer- en providerkosten gescheiden; `test_costs_free.py` aangepast, `test_ie_costs_freefirst.py` |
| G2-D | UI (Peil) | Niet gestart | `apps/web/` (schermen Ontdekken, Definities, Prowlarr-overstap; uitbreiding indexerschermen en setup-wizard) | — | routes van S3, S4, S5, S7 | A §14, T §4.13; alleen Peil-onderdelen; Nederlandse teksten; `test_ie_sec_xss` (web + Playwright) |
| G2-E (optioneel, P2) | Alleen-lezen compat-deel van de Prowlarr-API | Niet gestart | `features/prowlarr_compat/` | — | G2-A; aangetoonde behoefte | F-49; elke schrijfroute weigert; standaard uit; `test_ie_compat_readonly.py` |

Ook in golf 2: `backups.py` krijgt de indeling van de nieuwe tabellen (A §8) — bij G2-A, met `test_ie_backup_restore.py`.

## 6. Golf 3 — proeven over het geheel en afronding

| # | Onderdeel | Status | Beoogde bestanden | Testbewijs | Afhankelijkheden | Acceptatiecriteria |
|---|---|---|---|---|---|---|
| G3-1 | Pariteitsproef | Niet gestart | `tests/stack/ie_pariteit.py` | — | golf 2 | native levert minstens de releases van de Prowlarr-simulator voor film, serie, anime, id-zoeken en RSS |
| G3-2 | Verse installatie zonder Prowlarr | Niet gestart | `tests/stack/` + Playwright | — | golf 2 | setup → K1-bron via ontdekking → zoeken → feed → verzending, zonder Prowlarr-koppeling |
| G3-3 | MediaGuard-contractproef | Niet gestart | `tests/stack/mediaguard_contract.py` (uitbreiden) | — | golf 2 | gepinde MediaGuard-kern in stand `direct` zet de twee MSO-regels in nep-Sonarr/-Radarr; de test van de indexer in de fork lukt; MSO schrijft niets in de forks (`test_ie_no_arr_writes.py`) |
| G3-4 | Overstapproef met terugval | Niet gestart | `tests/stack/ie_overstap.py` | — | S7, golf 2 | 13 stappen tegen de simulatoren; terugval herstelt de begintoestand; Prowlarr-simulator ongemoeid buiten MSO's eigen registratie |
| G3-5 | Prestatieproef | Niet gestart | `docs/test-evidence/` | — | S8-4, golf 2 | gemeten waarden voor 10/50/100/250/500 naast de streefwaarden uit A §15.1; afwijking verklaard |
| G3-6 | Image en manifest | Niet gestart | `deploy/allinone/`, `deploy/manifest/` (alleen indien nodig) | — | G3-5 | meegeleverde catalogus met herkomst- en licentiebestand in de image; upgrade vanaf de vorige versie met terugval |
| G3-7 | Documentatie | Niet gestart | `ARCHITECTURE.md`, `SECURITY.md`, `INTEGRATION_MEDIAGUARD.md`, `docs/USER_GUIDE.md`, `docs/MIGRATION.md`, `docs/HARDWARE_ACCEPTANCE.md`, `CHANGELOG.md`, `README.md` | — | alles hierboven | documenten beschrijven wat gebouwd en getest is; de gewijzigde interface MSO↔MediaGuard staat in het projectoverzicht (integratie-reviewer) |

G3-1, G3-2 en G3-4 kunnen naast elkaar worden geschreven (eigen bestanden); het draaien gaat één voor één via het
testslot.

## 7. Poorten

| Poort | Tussen | Voorwaarde |
|---|---|---|
| P-0 | golf 0 → 1 | de vier documenten gemerged; open punten met besluit of bewust uitgesteld |
| P-1 | golf 1 → 2 | acht sporen gemerged met groene CI; alle tests uit T §5 voor S1–S8 aanwezig |
| P-2 | golf 2 → 3 | zoeken en feeds werken met Prowlarr uit (bewijs uit G2-A) |
| P-3 | golf 3 → vrijgave | G3-1 t/m G3-5 met bewijs; documentatie bijgewerkt; de bestaande poort P-INSTALLATIE blijft apart gelden |

## 8. NIET GEVALIDEERD

- Deze planning is niet beproefd: of de acht sporen werkelijk zonder bestandsoverlap kunnen bouwen, blijkt pas bij
  de uitvoering. Bekende zwakke plek: het gegenereerde OpenAPI-bestand (§4.3) en tests die het schema of de
  migratielijst als geheel bewaken (bijvoorbeeld de upgradeproef van de image).
- Bestandsnamen onder "Beoogde bestanden" zijn voornemens; de uitvoerder mag binnen zijn eigen map anders indelen,
  niet daarbuiten.
- De klassen in §4.1 zijn een voorstel; de orchestrator kiest de klasse per taak.
- Geen enkel testbestand uit deze checklist bestaat; er is niets gedraaid, lokaal noch in CI.
- Niets is gecontroleerd tegen een echte NAS, Emby, indexer, provider of account.

**Open punten voor de eigenaar**

| # | Punt | Aanbeveling |
|---|---|---|
| L-1 | Licenties nalezen (wijkt mogelijk af van de aanname in de opdracht) | vóór S3-4 afhandelen |
| L-2 | Afhankelijkheden voor YAML en HTML | zuiver Python, vastgepind met hash |
| O-3 | Eén feed per protocol of ook per bereik | één per protocol; herzien na G3-3 |
| O-5 | Achtergebleven `(Prowlarr)`-indexers in de forks na de overstap | handeling van de eigenaar met instructie; hulp in MediaGuard als aparte taak |
