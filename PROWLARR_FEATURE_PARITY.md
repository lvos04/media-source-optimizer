# Prowlarr-functiepariteit — Media Source Optimizer

**Status: Bezig** (Fase 0, bindend ontwerp; er is in deze fase geen code gewijzigd en niets gedraaid).

Dit document legt per Prowlarr-functie vast wat MSO al heeft, wat ontbreekt, waar MSO het beter doet, wat in ons
ecosysteem overbodig is en met welke prioriteit en acceptatiecriteria het gat dicht moet. Het hoort bij
`INDEXER_ENGINE_ARCHITECTURE.md` (ontwerp), `INDEXER_SECURITY_THREAT_MODEL.md` (dreigingen) en
`IMPLEMENTATION_CHECKLIST.md` (planning).

## 1. Bronnen van deze audit

| Bron | Hoe gebruikt |
|---|---|
| MSO-repo, branch `feat/prowlarr-vervanging-f0` (basis `566f971`) | gelezen: `ARCHITECTURE.md`, `INTEGRATION_MEDIAGUARD.md`, `SECURITY.md`, `apps/core/mso/` (o.a. `connectors/prowlarr.py`, `features/indexers/*`, `features/search/*`, `features/newznab_server/*`, `security.py`, migratie `0100_indexers_search.sql`), `apps/mocks/msomocks/`, `.forgejo/workflows/` |
| MediaGuard Ultimate, werkbranch op commit `dfcbf39` (alleen gelezen) | `apps/core/mediaguard/provisioning/{prowlarr,prowlarr_sync,engine,store,templates,api}.py`, `migration/{aftercare,wizard,importer}.py` |
| Prowlarr | functielijst uit algemene kennis van de publieke documentatie en van API v1; **niet** nagelezen in de Prowlarr-broncode en niet tegen een draaiende Prowlarr gecontroleerd (zie §7) |

## 2. Uitgangspunt: wat MSO vandaag is

MSO is vandaag een *laag bovenop* Prowlarr plus een kleine eigen indexerkern:

- **Prowlarr als hub**: `connectors/prowlarr.py` leest status, health, indexers, indexerstatus, statistieken,
  geschiedenis, tags, applications en schema, en zoekt via Prowlarr. Schrijven doet MSO alleen om zichzelf als
  indexer te registreren (wijzigingsset `toestemming_nodig`).
- **Directe indexers**: `features/indexers/registry.py` + `newznab_client.py` bedienen Newznab, Torznab en Spotweb
  (tabel `direct_indexers`, sleutel alleen in de kluis, limiet per minuut, dagquotum, backoff, capabilities).
- **Eigen feeds**: `features/newznab_server` levert `/newznab/api` en `/torznab/api` (`caps`, `search`, `tvsearch`,
  `movie`, `get`) met consumentsleutels (`newznab_consumers`), limieten en een ondoorzichtig downloadtoken
  (`release_cache`) zodat een bovenstroomse URL met sleutel nooit naar buiten gaat.
- **Bewaking tegen kringen**: `features/search/origin.py` (trace, hop-limiet, bron-graaf).
- **Beoordeling**: `features/indexers/reliability.py` (beschikbaarheid × vals-positief × vertraging, minimaal 5
  metingen).

De vervanging betekent dus: de hub-afhankelijkheid wegnemen en de eigen kern uitbreiden tot een volwaardige engine.
Niets van het bovenstaande wordt herschreven.

## 3. Functiematrix

Legenda prioriteit: **P0** = nodig om Prowlarr te kunnen uitzetten zonder verlies; **P1** = nodig voor gelijke
dagelijkse bruikbaarheid; **P2** = later of alleen bij aangetoonde behoefte. "Tests" noemt de beoogde testbestanden
(nieuwe namen beginnen met `test_ie_`); bestaande tests staan er bij naam.

### 3.1 Indexerbeheer en protocollen

| # | Prowlarr-functie | Reeds in MSO | Ontbreekt / gedeeltelijk | Waar MSO het beter doet | Overbodig bij ons | Prio | Acceptatiecriteria | Tests |
|---|---|---|---|---|---|---|---|---|
| F-01 | Generieke Newznab-indexer | ja: `registry.py`, `newznab_client.py` | antwoordgrootte niet begrensd; adres niet vastgepind na controle | sleutel alleen in kluis; quotum en backoff per bron | — | P0 | bestaand gedrag blijft; antwoord > limiet wordt afgebroken met status `error`; verbinding gaat naar het gecontroleerde adres | `test_indexers_direct.py`, `test_ie_fetch_limits.py` |
| F-02 | Generieke Torznab-indexer | ja (zelfde client, `protocol=torrent`) | als F-01 | privévlag en freeleech afgeleid; nep-releasecontrole vóór verzenden | — | P0 | als F-01; infohash v1/v2 in het resultaat | `test_indexers_direct.py`, `test_ie_adapter_torznab.py` |
| F-03 | Spotweb | ja (`kind=spotweb`, vast `?page=newznabapi`) | — | — | — | P0 | ongewijzigd | `test_indexers_direct.py` |
| F-04 | Ingebouwde indexerdefinities (Cardigann-YAML) | nee | volledig | alleen een veilige subset als *data*; herkomst, licentie en SHA-256 per definitie; quarantaine | definities die inloggen met challenge-oplossing, JavaScript of eigen code vereisen | P0 (subset), P2 (breedte) | een definitie uit de subset levert genormaliseerde resultaten; een definitie buiten de subset wordt geweigerd met reden; er wordt nooit code uit een definitie uitgevoerd | `test_ie_definitions_schema.py`, `test_ie_definitions_interpreter.py`, `test_ie_definitions_hostile.py` |
| F-05 | Indexers in eigen code (niet-YAML) | nee | per indexer een adapter | — | grotendeels: alleen bouwen bij aangetoonde behoefte en toegestane toegang | P2 | — | — |
| F-06 | RSS-/Atom-feed als bron | nee | adapter `rss` | — | — | P1 | feed met `enclosure` of magnet levert resultaten; geen zoekfunctie → alleen profiel "RSS-volgen" | `test_ie_adapter_rss.py` |
| F-07 | Generieke HTTP/JSON- en XML-bron | nee | adapters `http_json`, `http_xml` met declaratieve veldtoewijzing | — | — | P1 | veldtoewijzing via vast padformaat; geen expressietaal met uitvoering | `test_ie_adapter_json.py`, `test_ie_adapter_xml.py` |
| F-08 | HTML-indexers (scrape) | nee | alleen via de definitie-subset, en alleen voor indexers waarvan de toegang is toegestaan (klasse K1–K3, K7) | toegangsclassificatie vooraf; geen omzeiling | alles wat een challenge, CAPTCHA of afgeschermde login vereist | P1 | HTML wordt met een zuivere parser gelezen, met limieten op grootte, diepte en tijd | `test_ie_definitions_html.py` |
| F-09 | Indexer toevoegen uit een catalogus (zoeken, filteren op protocol/taal/privacy) | nee | catalogus + UI | automatische ontdekking, toegangsklasse en proefperiode; gratis bronnen worden zelf beheerd | — | P0 | catalogus toont herkomst, licentie, toegangsklasse; toevoegen van K1 kost geen handeling van de gebruiker | `test_ie_discovery_catalog.py` |
| F-10 | Indexer testen (enkel en alles) | ja: `direct_test`, `direct_test_adhoc` | "alles testen" als één taak | uitslag wordt geclassificeerd (auth, quotum, tijd, categorie) | — | P0 | test verandert niets; uitslag per indexer in de UI | `test_indexers_direct.py`, `test_ie_health.py` |
| F-11 | Capabilities ophalen (`t=caps`) | ja: `parse_caps`, `caps_checked_at` | periodiek verversen als taak | categoriekeuze volgt de capabilities | — | P0 | verouderde capabilities worden ververst; fout laat de oude staan | `test_ie_capabilities.py` |
| F-12 | Categorietoewijzing naar de Newznab-standaard | gedeeltelijk: 4 MediaGuard-categorieën (`domain/categories.py`) | toewijzing van indexer-eigen categorieën naar de standaard, per definitie | bron-scope `normal`/`anime` gelijk aan MediaGuard | muziek, boeken, strips, software, volwassenen: buiten het doel van het platform | P0 | elke bron levert standaardcategorieën; onbekende categorie → `other`, nooit weggegooid zonder telling | `test_ie_category_mapping.py` |
| F-13 | Meerdere basisadressen/spiegels per indexer | nee | lijst in de definitie; keuze door gezondheid | automatische wissel bij storing, met audit | — | P1 | wissel alleen tussen adressen uit de ondertekende definitie | `test_ie_mirrors.py` |
| F-14 | Prioriteit per indexer | gedeeltelijk: rangorde op betrouwbaarheid (`service._rank`) | handmatige prioriteit | prioriteit volgt de score met onzekerheid | handmatige prioriteit als hoofdmiddel | P2 | eigenaar kan een bron vastzetten; dat geldt als "eigen keuze" (`change_overrides`) | `test_ie_scoring_override.py` |
| F-15 | Limieten per indexer (zoek- en ophaallimiet) | ja: `rate_per_min`, `daily_quota`, `indexer_usage` | limiet voor ophalen apart; limiet uit de antwoordkoppen lezen | quotumbewuste planning | — | P0 | boven de limiet wordt niets verstuurd; status `rate_limited` | `test_ie_ratelimit.py` |
| F-16 | Indexerstatus met oplopende wachttijd na fouten | ja: `consecutive_failures`, `backoff_until` | stroomonderbreker met halfopen stand | zie `INDEXER_ENGINE_ARCHITECTURE.md` §7 | — | P0 | na N fouten open; één proefverzoek na de wachttijd | `test_ie_breaker.py` |
| F-17 | Torrent-instellingen per indexer (minimum seeders, seedratio/-tijd) | gedeeltelijk: torrentbeleid in `features/torrent/policy.py` | minimum seeders per bron in de feed | seedverplichtingen van privétrackers zijn een vergrendelde grens | seedratio per indexer doorgeven aan Sonarr/Radarr (MediaGuard richt de downloadclients in) | P1 | filter op seeders in de feed instelbaar per consument | `test_ie_feed_filters.py` |
| F-18 | Indexer aan/uit, bewerken, verwijderen, in bulk | ja voor directe indexers (`direct_*`, admin) | bulk | elke wijziging in het auditlogboek | — | P1 | bulkactie = één auditregel per indexer | `test_ie_bulk.py` |

### 3.2 Zoeken, feeds en downloaden

| # | Prowlarr-functie | Reeds in MSO | Ontbreekt / gedeeltelijk | Waar MSO het beter doet | Overbodig bij ons | Prio | Acceptatiecriteria | Tests |
|---|---|---|---|---|---|---|---|---|
| F-20 | Handmatig zoeken over alle indexers | ja: `features/search/service.py` (tijdbudget, ontdubbeling op protocolidentiteit) | zoeken zonder Prowlarr als hub is alleen direct/Spotweb | kwaliteitspoorten van MediaGuard; uitleg per bron (`SourceReport`) | — | P0 | zoeken werkt met Prowlarr uitgeschakeld en levert per bron een status | `test_search_service.py`, `test_ie_orchestrator_no_prowlarr.py` |
| F-21 | Zoeken op IMDb/TMDb/TVDb, seizoen/aflevering | ja in `SearchQuery` en `build_params` (volgt capabilities) | terugval naar tekstzoeken als de bron geen id ondersteunt | absolute nummering voor anime | — | P0 | id-zoekopdracht valt terug op titel + jaar met markering "minder zeker" | `test_ie_id_matching.py` |
| F-22 | Newznab-/Torznab-endpoint per indexer (`/{id}/api`) | gedeeltelijk: één samengevoegd endpoint per protocol | endpoint per indexer | één endpoint voorkomt N registraties in Sonarr/Radarr | endpoint per indexer voor de forks (besluit ADR, architectuur §10) | P2 | alleen bouwen als een afnemer het aantoonbaar nodig heeft | — |
| F-23 | RSS-synchronisatie (tekstloze zoekopdracht) | ja: backends met `rss=True`, `readiness.py` | RSS van de nieuwe adapters | alleen eigen bronnen, nooit teruggekaatst | — | P0 | tekstloze vraag levert de nieuwste echte releases; lege bron → lege feed, geen verzonnen resultaten | `test_newznab_own_sources.py`, `test_ie_rss.py` |
| F-24 | Downloaden via de manager (proxy of doorverwijzing) | ja: `t=get` met token, sleutel wordt uit de kluis teruggezet | magnet-/doorverwijsketens van HTML-indexers | bovenstroomse sleutel verlaat MSO nooit; nep-releasecontrole | doorverwijsmodus (lekt de bovenstroomse URL) | P0 | download gaat altijd via MSO; doorverwijzing van de bron wordt hooguit begrensd gevolgd en elk doel opnieuw gecontroleerd | `test_newznab_server.py`, `test_ie_download_resolution.py` |
| F-25 | Handmatig versturen naar een downloadclient | ja: `search/api.send`, `search_sends` (idempotent) | — | aparte categorie `mso-<categorie>` in gekoppelde modus | downloadclients beheren in de indexermanager | — | ongewijzigd | bestaande tests |
| F-26 | Zoekresultaten sorteren en filteren | ja | — | nep-releases onderaan; taal- en kwaliteitsvlaggen | eigen filterverzamelingen in de UI | P2 | — | `test_search_relevance.py` |

### 3.3 App-sync, tags en proxy's

| # | Prowlarr-functie | Reeds in MSO | Ontbreekt / gedeeltelijk | Waar MSO het beter doet | Overbodig bij ons | Prio | Acceptatiecriteria | Tests |
|---|---|---|---|---|---|---|---|---|
| F-30 | Applications: indexers synchroniseren naar Sonarr/Radarr (volledig / alleen toevoegen / uit) | nee | — | MediaGuard zet in de stand `direct` zelf de MSO-feeds in de forks (bestaande code `plan_indexers`); er is dus één inrichter | **ja**: een tweede sync-motor naast MediaGuard zou dubbele reconciliatie geven | — (bewust niet) | MSO schrijft nooit in Sonarr/Radarr; de forks kennen MSO via MediaGuards inrichting | `tests/stack/mediaguard_contract.py` (uitbreiden), `test_ie_no_arr_writes.py` |
| F-31 | Sync-profielen (RSS / automatisch / interactief per app) | nee | — | MediaGuard bepaalt die vlaggen per instantie (`indexer_flags`: uit bij schaduw- of pauzestand) | ja | — | — | — |
| F-32 | Andere apps (muziek, boeken, enz.) | nee | — | — | ja: het platform kent alleen films, series en anime | — | — | — |
| F-33 | Tags om indexers aan apps te koppelen | gedeeltelijk: MSO leest de tags `anime`/`normal` als bron-scope | eigen scope per native indexer (bestaat al als `scopes`) | scope wordt afgedwongen in de zoekplanning; een anime-bron bedient nooit `tv`/`movies` | vrije tags | P0 | scope van een native indexer wordt bij ontdekking voorgesteld (anime-herkenning) en is aanpasbaar | `test_ie_scopes.py` |
| F-34 | Indexerproxy's (HTTP, SOCKS) | nee | uitgaande proxy per indexer of globaal | proxy-adres valt onder dezelfde SSRF-controle | — | P2 | proxy alleen door een beheerder; inloggegevens in de kluis | `test_ie_proxy.py` |
| F-35 | Challenge-oplosser als proxy | nee | — | — | **verboden**: MSO bouwt geen omzeiling van CAPTCHA of toegangscontrole; zulke indexers krijgen klasse K8 | — | een definitie die dit vereist wordt geweigerd | `test_ie_definitions_hostile.py` |

### 3.4 Statistiek, geschiedenis, gezondheid, beheer

| # | Prowlarr-functie | Reeds in MSO | Ontbreekt / gedeeltelijk | Waar MSO het beter doet | Overbodig bij ons | Prio | Acceptatiecriteria | Tests |
|---|---|---|---|---|---|---|---|---|
| F-40 | Statistieken per indexer (zoekvragen, ophalingen, responstijd, fouten) | ja: `observations` (`search.ok/empty/error/latency_ms`), `indexer_usage`, uurcompressie | per categorie | 17 dimensies met betrouwbaarheidsinterval en proefperiode | statistiek per user-agent of host | P0 | cijfers per bron en per categorie over instelbare vensters | `test_ie_scoring_*.py` |
| F-41 | Geschiedenis (zoekvragen, ophalingen, auth-pogingen) | gedeeltelijk: `search_sends`, `download_outcomes`, `observations`, `audit_log` | één geschiedenisoverzicht per indexer | uitkomst van de download wordt aan de bron toegerekend (succes, vals-positief) | — | P1 | per indexer een tijdlijn uit bestaande tabellen (geen nieuwe opslag van zoektermen dan nodig) | `test_ie_history_view.py` |
| F-42 | Systeemgezondheid (meldingen over indexers, updates, proxy's) | ja: `connectors/monitor`, status per directe indexer | meldingen voor definities en catalogus | één inbox "Wacht op jou" in plaats van losse waarschuwingen | — | P0 | een kapotte indexer geeft hooguit één open item | `test_calm_inbox.py` (uitbreiden) |
| F-43 | Meldingen naar buiten (Connect) | nee | — | — | ja voorlopig: de Hub ontvangt gebeurtenissen via de bestaande koppelroutes | P2 | — | — |
| F-44 | Back-up en herstel | ja: `backups.py` (ook vóór upgrade, oudere dumps, geheimen standaard niet mee) | nieuwe tabellen indelen: catalogus en definities zijn opnieuw op te halen, instellingen en scores niet | herstel zet de modus nooit terug | — | P0 | herstel van een dump van vóór de engine werkt; definities worden na herstel opnieuw gecontroleerd op SHA-256 | `test_ie_backup_restore.py` |
| F-45 | Authenticatie, API-sleutel, rollen | ja: sessie + CSRF, rollen, machine-sleutels met scopes | — | fijnere rollen; sleutels met vaste scope | — | P0 | nieuwe routes volgen de bestaande rolregels | per route een rollentest |
| F-46 | Logbestanden en -niveau | ja: geredigeerd logfilter | — | geen geheim in een logregel | — | P0 | nieuwe geheimvormen (cookies, passkeys van indexers) worden geredigeerd | `test_ie_redaction.py` |
| F-47 | Definities automatisch bijwerken | nee | Update Manager | integriteit, gefaseerde uitrol, quarantaine, automatische terugval | — | P0 | zie architectuur §9 | `test_ie_updates_*.py` |
| F-48 | Zelf-update van de applicatie | n.v.t. | — | de app wordt als Custom App-image bijgewerkt | ja | — | — | — |
| F-49 | Officiële REST-API v1 van Prowlarr | nee (MSO heeft een eigen `/api/v1`) | compatibiliteit | — | grotendeels: zie ADR; hooguit een alleen-lezen deel, standaard uit | P2 | elke schrijfroute van de compat-laag antwoordt met een weigering | `test_ie_compat_readonly.py` |
| F-50 | Import van een bestaande Prowlarr-inrichting | gedeeltelijk: `prowlarr_sync.sync_sources` leest indexers, tags, health | Migration Assistant | geheimen worden niet blind overgenomen; Prowlarr wordt nooit verwijderd | — | P0 | zie architectuur §11 | `test_ie_migration_*.py` |

### 3.5 Wat MSO toevoegt dat Prowlarr niet heeft

| Onderdeel | Bestaat al | Uitbreiding in dit traject |
|---|---|---|
| **Autopilot** met afkoeling, noodrem, "Wacht op jou", "Wat MSO deed", voetafdruk | `features/automation`, `features/overview` | onderhoud van indexers als nieuw gebied (architectuur §12) |
| **Scoring met betrouwbaarheidsinterval** | `reliability.py` (één getal, min. 5 metingen) | 17 dimensies, per categorie, Wilson-ondergrens, proefperiode, uitleg |
| **Free-first kostenoptimalisatie** | `features/costs` (prijs per dienst, "wat als ik uitschakel") | gratis bronnen eerst, betaalde alleen bij aantoonbare meerwaarde; indexerkosten gescheiden van Usenet-providerkosten |
| **Discovery** | — | ontdekking uit vertrouwde catalogi, 8 toegangsklassen, 15 stappen |
| **Quarantaine** | blacklist met TTL (`recovery/blacklist.py`), nep-releasecontrole (`domain/releasegate.py`) | quarantaine van indexers én van definities |
| **Kringbewaking** | `search/origin.py` | uitgebreid naar de keten Sonarr/Radarr → MSO → bron |
| **Herstel** | `features/recovery` | orchestrator levert kandidaten; MediaGuard houdt de eindbeslissing |

### 3.0 Stand van de adapters (golf 3B ronde 2, 9 dec 2026 — Bezig)

De tabellen hierboven zijn het ontwerp uit fase 0. Werkelijke stand, alleen tegen simulators beproefd:

| Adapter | Gebouwd | Te koppelen via `registry.save` en de indexer-API | Beperking |
|---|---|---|---|
| `newznab`, `torznab`, `spotweb` | ja | ja (via `kind`) | — |
| `rss` | ja | ja (`adapter: rss`) | zoekt niet op tekst (bij een tekstvraag `skipped_scope`); levert wel de RSS-lijst |
| `http_json`, `http_xml`, `html` | ja | ja, met veldtoewijzing (`mapping`) | een inloggeheim is via dit pad niet in te stellen; telt alleen mee voor de RSS-lijst met `mapping.rss: true` |
| `definition` | ja | ja, met een `definition_id` dat een actieve definitie heeft | inloggeheim alleen als het veld `apikey` volstaat |

**Torrent zonder Prowlarr (MSO 1.7.2, 11 dec 2026 — Bezig):**

- **Meegeleverde definities** (`apps/core/mso/features/indexer_definitions/bundled.py`, eigen werk, clean-room,
  GPL-3.0-only, SHA-256 per bestand): `nyaa-si`, `subsplease-rss`, `eztv-api`, `torrents-csv`, `yts-api`. Ze laden
  onder het register `meegeleverd` bij de start van API en werker (`init_runtime`, onder de upgradelock) en bij elke
  ontdekkingsronde (`updater.ensure_bundled`, idempotent; een definitie van een ander register wordt nooit
  overschreven). Ze doorlopen dezelfde keuring
  (`parser.parse` + `compat`). Geen van deze bronnen vraagt een account, sleutel, challenge of CAPTCHA; K8 blijft
  geweigerd.
- **Definitie-adapter:** `rss` (vraag zonder term, `rss=True` in de capabilities), een magnet uit de infohash als de
  bron geen link geeft, en een gezondheidsproef die bij nul resultaten niet faalt.
- **Ontdekking:** de catalogus heeft naast de voorbeeldregels zes echte K1-torrentbronnen: `animetosho` (Torznab),
  `nyaa-si`, `subsplease`, `eztv`, `torrents-csv`, `yts` (adapter `definition`). Een regel kan `definition_id` of een
  veldtoewijzing (`mapping`) dragen (opgeslagen in `access`, geen migratie). De ontdekking maakt elke adapter aan
  (`kind` = protocolfamilie, `adapter` = engine) en zet hem via de proef op actief; `choose`/`activate` maken de
  indexer direct aan als de proef mag.
- **Beheer-API:** `POST /api/v1/definitions/install` (beheerder) installeert één definitie via de normale ronde
  (keuring, SHA-256, overzicht, quarantaine, audit) en zet haar op actief. `GET /api/v1/definitions` toont per
  definitie `label`, `protocol`, `links`, `active_version`, `login_method`. `POST /api/v1/indexers/direct/test`
  neemt `adapter`, `definition_id`, `mapping` en `access_class` mee.
- **Overstap:** de assistent zet Cardigann-indexers met een catalogustegenhanger (`nyaasi`, `torrentscsv`, `eztv`,
  `yts`, `subsplease`, `animetosho`) om naar de native definitie of Torznab; het adres komt uit de catalogus, er
  wordt niets uit Prowlarr overgenomen.

Testbewijs (alles mock): `apps/core/tests/unit/test_indexer_access_class.py`,
`apps/core/tests/unit/test_torrent_without_prowlarr.py`. NIET GEVALIDEERD: de vorm van de echte feeds en API's van
deze bronnen; die kan wijzigen en is alleen tegen zelfgeschreven nepantwoorden beproefd.

## 4. Samenvatting van het gat

- **P0 (zonder dit kan Prowlarr niet uit):** F-04 (subset), F-09, F-12, F-16, F-20, F-21, F-23/F-24 voor nieuwe
  adapters, F-33, F-40, F-42, F-44, F-47, F-50, en de hardening van F-01/F-02.
- **P1:** F-06, F-07, F-08, F-13, F-17, F-18, F-41.
- **P2 of alleen bij aangetoonde behoefte:** F-05, F-14, F-22, F-26, F-34, F-43, F-49.
- **Bewust niet:** F-30, F-31, F-32, F-35, F-48.

Pariteit betekent hier dus **niet** dat MSO Prowlarr functie voor functie nabouwt. Het criterium is: een installatie
met alleen MSO en MediaGuard vindt en levert minstens dezelfde releases voor films, series en anime als dezelfde
installatie met Prowlarr, gemeten met de simulatoren (zie de checklist, onderdeel "Pariteitsproef").

## 5. Licentie-audit

### 5.1 Vastgestelde feiten

- **MSO**: het bestand `LICENSE` in de wortel bevat de tekst van de *GNU General Public License, versie 3*
  (29 juni 2007). `apps/core/pyproject.toml` vermeldt `GPL-3.0 (see LICENSE in the repository root)` en `README.md`
  "Licentie: GPL-3.0". Nergens staat "of later"; behandel MSO daarom als **GPL-3.0 zonder de keuze voor een latere
  versie**, tot de eigenaar anders besluit.

### 5.2 Aannames die vóór de eerste overname gecontroleerd moeten worden

De opdracht gaat ervan uit dat Prowlarr en Jackett/Cardigann onder GPL-3.0 vallen. Dat is in deze fase **niet in de
licentiebestanden van die projecten nagelezen** (geen netwerkactie in Fase 0). Uit algemene kennis:

- Prowlarr (applicatie): GPL-3.0. Verenigbaar met MSO.
- De verzameling indexerdefinities van Prowlarr: licentie **per bron na te lezen**; ga niet uit van de licentie van
  de applicatie.
- Jackett: volgens algemene kennis mogelijk GPL-2.0 in plaats van GPL-3.0. Een werk dat *alleen* onder versie 2 valt
  is **niet** verenigbaar met GPL-3.0; "versie 2 of later" wel. Tot dit is nagelezen geldt Jackett als **niet
  toegestane bron** voor overname van definities.

Dit verschil met de opdrachttekst is een open punt (zie §7 en de checklist, onderdeel L-1).

### 5.3 Bindende regels

1. **Definities zijn data, nooit code.** Een externe definitie wordt alleen als gegevensbestand gelezen door de
   interpreter van de veilige subset (architectuur §4.3). Geen `eval`, geen sjabloontaal met uitvoering, geen
   scripts, geen dynamische import, geen deserialisatie van objecten (YAML alleen met de veilige lader).
2. **Geen blinde kopie.** Elke definitie in de catalogus heeft een herkomstregel: bron (project en pad), commit of
   versie van de bron, ophaaldatum, licentie (SPDX-aanduiding), SHA-256 van het bestand zoals opgehaald, en of het
   bestand ongewijzigd of aangepast is (met de aanpassing in het kort).
3. **Geen definitie zonder bekende, verenigbare licentie.** Onbekend of onverenigbaar → klasse K8 (geblokkeerd), niet
   in de catalogus.
4. **Meeleveren is verspreiden.** Definities die in de image worden meegeleverd, krijgen een bestand met alle
   herkomstregels en de licentietekst in de image (`deploy/allinone`), en de bron blijft opvraagbaar. Definities die
   de installatie zelf ophaalt, worden met dezelfde herkomstregel in de database opgeslagen.
5. **Geen overname van programmacode** uit Prowlarr of Jackett. Gedrag wordt opnieuw gebouwd vanuit openbare
   protocolbeschrijvingen (Newznab, Torznab) en eigen ontwerp; waar toch een fragment wordt overgenomen, staat de
   bron in de kop van het bestand en in `apps/web/PROVENANCE.md`-stijl in een herkomstbestand.
6. **Namen en merken.** MSO noemt zich nergens Prowlarr; de compat-laag (als die er komt) meldt zich als MSO.
7. **Controle in CI.** Een test weigert een catalogusregel zonder volledige herkomst of met een niet-toegestane
   licentie (`test_ie_definitions_provenance.py`).

## 6. Tests bij dit document

De kolom "Tests" hierboven is de bindende lijst. Overkoepelend:

| Proef | Inhoud | Vorm |
|---|---|---|
| Pariteitsproef | dezelfde zoekvragen (film, serie, anime, id-zoeken, RSS) tegen (a) de Prowlarr-simulator en (b) de native engine met dezelfde gesimuleerde bovenstroomse indexers; (b) levert minstens de releases van (a) | `tests/stack`, via het testslot |
| Verse installatie zonder Prowlarr | setup, één K1-bron via ontdekking, zoeken, feed, verzending | `tests/stack` + Playwright tegen de teststack |
| Herkomstproef | elke catalogusregel heeft herkomst en toegestane licentie | pytest |

## 7. NIET GEVALIDEERD

- De Prowlarr-functielijst is niet tegen de Prowlarr-broncode of een draaiende Prowlarr gecontroleerd; onderdelen
  kunnen per Prowlarr-versie afwijken (met name sync-profielen, proxy's en statistiekvelden).
- De licenties van Prowlarr, van de definitieverzameling en van Jackett zijn niet in hun eigen licentiebestanden
  nagelezen (§5.2).
- Er is niets gebouwd of gedraaid: geen test, geen build, geen stack. Alle acceptatiecriteria zijn beoogd, niet
  aangetoond.
- Geen controle tegen een echte NAS, echte indexers, accounts of providers.
- De gebruiksvoorwaarden van individuele indexers (geautomatiseerd gebruik toegestaan of niet) zijn niet beoordeeld;
  dat gebeurt per catalogusregel bij de toegangsclassificatie.
