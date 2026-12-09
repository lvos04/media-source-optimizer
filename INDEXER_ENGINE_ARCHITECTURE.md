# Architectuur — Native Indexer Engine (Prowlarr-vervanging)

**Status: Bezig** (Fase 0, bindend ontwerp; er is in deze fase geen code gewijzigd en niets gedraaid).

Bijbehorend: `PROWLARR_FEATURE_PARITY.md` (wat moet er komen), `INDEXER_SECURITY_THREAT_MODEL.md` (dreigingen en
verplichte tests), `IMPLEMENTATION_CHECKLIST.md` (planning en sporen). Bestaande basis: `ARCHITECTURE.md`,
`INTEGRATION_MEDIAGUARD.md`, `SECURITY.md`.

| Sectie hier | Onderwerp | Opdracht |
|---|---|---|
| 1–3 | uitgangspunten, hergebruik, plaats in de code | §4 |
| 4 | Native Indexer Engine | §4–§5 |
| 5 | Discovery en beheer van gratis indexers | §6 |
| 6 | Scoring Engine | §7 |
| 7 | Search Orchestrator | §8 |
| 8 | Gegevensmodel | §4 |
| 9 | Definition Update Manager | §9 |
| 10 | ADR MediaGuard-integratie | §10 |
| 11 | Prowlarr Migration Assistant | §11 |
| 12 | Autopilot-onderhoud | §12 |
| 13 | Free-first Cost Optimizer | §13 |
| 14 | UI (Peil) en API | §15 |
| 15 | Prestaties en middelen | §16 |
| 16 | NIET GEVALIDEERD en open punten | — |

## 1. Uitgangspunten

1. **Uitbreiden, niet herschrijven.** MSO heeft al een kleine indexerkern, eigen feeds, kluis, wijzigingssets,
   Autopilot, herstel, audit, back-up, migraties, de Peil-UI en de alles-in-één-image. De engine komt daar naast en
   onder, in nieuwe mappen; bestaande modules krijgen alleen de aansluitpunten.
2. **MSO werkt zonder Prowlarr én zonder MediaGuard.** Prowlarr wordt een optionele bron die uit kan; een verse
   installatie zonder Prowlarr is de hoofdweg, niet de uitzondering.
3. **MediaGuard beslist.** MSO levert bronnen, kandidaten en uitleg. Wat gewild is, welke kwaliteit, wat geïmporteerd
   wordt en hoe Sonarr/Radarr zijn ingericht, blijft bij MediaGuard.
4. **Definities zijn data.** Geen code van buiten wordt uitgevoerd (zie pariteit §5.3).
5. **Geen omzeiling.** Geen CAPTCHA-oplossing, geen omzeiling van toegangscontrole, geen registratie van accounts
   namens de gebruiker. Wat een mens moet doen, komt in "Wacht op jou".
6. **Standaard alleen-lezen blijft gelden.** De bestaande modi, de noodrem en de vergrendelde integriteitsgrenzen
   gelden onverkort voor alles wat de engine doet.

## 2. Wat wordt hergebruikt

| Bestaand | Bestand | Rol in de engine |
|---|---|---|
| Kluis (AES-256-GCM, naam als associated data) | `mso/vault.py` | alle indexergeheimen: `indexer.<slug>.<veld>` (bestaande naamgeving `indexer.<slug>.api_key`) |
| SSRF-controle, redactie, limiter | `mso/security.py` | basis van de veilige uitgaande laag (uitbreiding in §4.2) |
| HTTP-client zonder automatische doorverwijzing | `mso/connectors/base.py::http_client` | blijft voor LAN-diensten; indexers op internet gaan via de nieuwe ophaallaag |
| Directe indexers | `features/indexers/registry.py`, `newznab_client.py`, tabel `direct_indexers` | wordt de adapter `newznab`/`torznab`/`spotweb`; de tabel wordt de indexertabel van de engine |
| Bronnen en metingen | tabellen `sources`, `observations`, `observations_hourly`, `indexer_usage`, `download_outcomes` | invoer van de Scoring Engine; elke indexer blijft een rij in `sources` |
| Resultaatmodel | `domain/release.py::NormalizedRelease`, `dedupe`, `release_key` | het interne genormaliseerde resultaatmodel (aanvullingen in §4.4) |
| Categorieën | `domain/categories.py` | de vier bibliotheekcategorieën en bron-scopes |
| Zoekdienst | `features/search/service.py`, `backends.py`, `models.py` | de orchestrator plant; de dienst blijft de ingang; adapters melden zich als backend |
| Kringbewaking | `features/search/origin.py` | ongewijzigd principe, nieuwe knopen |
| Eigen feeds | `features/newznab_server/*`, `newznab_consumers`, `release_cache` | de koppeling met Sonarr/Radarr (ADR §10) |
| Nep-releasecontrole | `domain/releasegate.py` | bij elke downloadresolutie |
| Herstel | `features/recovery/*` | gebruikt de orchestrator voor kandidaten |
| Wijzigingssets | `mso/changes.py` | elke schrijfactie naar een extern systeem; nieuw doel alleen waar echt extern geschreven wordt |
| Autopilot, afkoeling, noodrem, eigen keuze | `features/automation/*`, `mso/state.py` | nieuw gebied `indexers` |
| "Wacht op jou", "Wat MSO deed" | `features/overview/autopilot.py` | inbox voor accounts, sleutels, betaling, quarantaine |
| Kosten | `features/costs/*` (`is_free_source`, diensten, simulatie) | Free-first (§13) |
| Taken | `mso/jobs.py` (`FOR UPDATE SKIP LOCKED`, idempotentie, backoff) | alle achtergrondwerk |
| Audit | `mso/audit.py`, `audit_log` | elke beheerhandeling |
| Back-up en migraties | `mso/backups.py`, `mso/db.py`, `migrations/` | nieuwe tabellen met volledige `down` |
| Koppelingsbewaking | `connectors/monitor.py` | patroon voor gezondheid per indexer |
| Simulatoren | `apps/mocks/msomocks/{newznab,spotweb,prowlarr,mediaguard,radarr}.py` | basis van het testlab |
| AI-adviseur (opt-in) | `features/ai` | alleen uitleg in gewone taal; nooit in het beslispad |

## 3. Plaats in de code

Nieuwe mappen onder `apps/core/mso/features/` (automatisch gevonden door `app.py`, dus geen centrale registratie):

```
indexer_engine/        contract.py  fetch.py  ratelimit.py  breaker.py  errors.py  health.py
indexer_engine/adapters/   newznab.py  torznab.py  spotweb.py  rss.py  http_json.py  http_xml.py  definition.py
indexer_definitions/   schema.py  loader.py  interpreter.py  htmlsel.py  updates.py  provenance.py
discovery/             catalog.py  classify.py  workflow.py  inbox.py  api.py
scoring/               dimensions.py  intervals.py  trial.py  explain.py  api.py
search_orchestrator/   profiles.py  planner.py  concurrency.py  matching.py
prowlarr_migration/    inventory.py  plan.py  steps.py  rollback.py  api.py
```

Bestaande bestanden die een aansluitpunt krijgen (pas in golf 2, één schrijver): `features/search/service.py`
(planning via de orchestrator), `features/indexers/registry.py` (adapterkeuze), `features/indexers/reliability.py`
(wordt een dunne doorverwijzing naar `scoring`), `features/newznab_server/api.py` (feedfilters),
`features/automation/evaluators.py` en `features/overview/autopilot.py` (nieuw gebied), `features/costs/imports.py`
(toegangsklasse in plaats van alleen "publieke torrent").

## 4. Native Indexer Engine

### 4.1 Adaptercontract

Elke adapter is een klasse die dit contract invult. De elf onderdelen zijn bindend; de handtekeningen hieronder zijn
de afspraak waartegen de sporen parallel bouwen.

| Onderdeel | Handtekening (Python) | Betekenis |
|---|---|---|
| **Config** | `config_schema() -> ConfigSchema`; `validate(cfg: dict) -> IndexerConfig` | velden met type, verplicht/optioneel, standaard; geen geheimen in `cfg` |
| **Auth** | `auth_spec() -> AuthSpec`; `authenticate(ctx) -> AuthState` | soort: `none`, `api_key`, `header`, `cookie_door_gebruiker`, `login_formulier` (alleen zonder challenge); geheimen komen uit de kluis via `ctx.secret(veld)` |
| **Capabilities** | `capabilities(ctx) -> Capabilities` | zoekvormen (`search`, `tvsearch`, `movie`), ondersteunde id's, categorieën, limieten, `rss` ja/nee |
| **Health** | `health(ctx) -> HealthResult` | lichte proef zonder bijwerking; uitslag in vaste klassen |
| **Search** | `search(ctx, query: SearchQuery) -> RawPage` | één verzoek of één pagina; geen eigen herhaling |
| **RSS** | `rss(ctx, cats, limit) -> RawPage` | nieuwste releases zonder zoekterm |
| **Parsing** | `parse(raw: RawPage) -> list[NormalizedRelease]` | zuiver: geen netwerk, geen klok, geen database |
| **Category Mapping** | `map_categories(native: list[str]) -> list[int]` | naar de Newznab-standaard; onbekend → 8000 (`other`) met telling |
| **Download Resolution** | `resolve_download(ctx, release) -> Fetched` | levert NZB, .torrent of magnet; elk tussendoel opnieuw gecontroleerd |
| **Rate Limiting** | `limits() -> RateSpec` | verzoeken per minuut, dagquotum, minimale tussentijd, gelijktijdigheid per host |
| **Error Classification** | `classify(exc_or_response) -> SourceError` | naar de bestaande `SOURCE_STATUSES` plus nieuwe (§4.5) |

Regels:

- Een adapter doet **zelf geen netwerk**: alles gaat via `ctx.fetch(...)` (de ophaallaag, §4.2). Daardoor gelden
  SSRF-controle, limieten, redactie, tijd- en groottegrenzen en de kringkop voor iedere adapter gelijk.
- Een adapter kent **geen database**. Toestand (cookies, laatste capabilities) wordt door de engine bewaard.
- `parse` is zuiver en dus te testen met vaste invoerbestanden (`tests/vectoren/`).
- Een adapter registreert zich via het bestaande `register_backend(...)`: daardoor ziet de zoekdienst hem zonder
  wijziging en is hij een bladknoop in de bron-graaf.

### 4.2 Veilige uitgaande ophaallaag (`indexer_engine/fetch.py`)

Bouwt op `security.check_url` en vult de gaten die bij het lezen zijn vastgesteld:

| Vastgesteld in de huidige code | Maatregel in de ophaallaag |
|---|---|
| `check_url` lost de naam op, daarna lost de HTTP-client hem opnieuw op (kans op omwisseling tussen controle en verbinding) | de verbinding gaat naar het **gecontroleerde adres** (vastgepind), met de oorspronkelijke naam voor TLS en `Host` |
| LAN-adressen zijn toegestaan (nodig voor SABnzbd e.d.) | beleid per bron: indexers uit de catalogus mogen **alleen publieke adressen**; LAN alleen voor klasse K7 (eigen beheer), ingevoerd door een beheerder |
| `newznab_client._get` leest het hele antwoord in het geheugen | gestreamd lezen met harde grens (standaard 8 MiB voor zoekantwoorden, 16 MiB voor NZB, 10 MiB voor .torrent zoals `crossseed.MAX_TORRENT_BYTES`), ook ná decompressie |
| doorverwijzingen worden niet gevolgd | blijft standaard; per adapter hooguit 3 stappen, elk doel opnieuw gecontroleerd, nooit van https naar http, geheimen niet mee naar een andere host |
| één time-out per verzoek | aparte grenzen: verbinden, eerste byte, totaal; plus een tijdbudget per zoekactie (bestaand `search.time_budget_s`) |

Verder: vaste `User-Agent` van MSO, alleen `gzip`/`deflate`, geen cookies tenzij de adapter ze declareert,
`X-MSO-Trace` alleen naar bronnen die in de bron-graaf als MSO-bewust staan (nooit naar een vreemde indexer).

### 4.3 Ondersteunde soorten

| Adapter | Bron van de inrichting | Opmerking |
|---|---|---|
| `newznab`, `torznab`, `spotweb` | bestaande `direct_indexers` | bestaande code, verplaatst achter het contract |
| `rss` | adres van een feed | alleen RSS-profiel; geen zoeken |
| `http_json`, `http_xml` | declaratieve veldtoewijzing (pad → veld) | padformaat is een vaste, kleine taal: sleutel, index, `*`; geen filters met uitvoering |
| `definition` | definitie uit de catalogus (veilige Cardigann-subset) | zie hieronder |

**Veilige Cardigann-subset.** Een definitie is een YAML-bestand dat met de veilige lader wordt gelezen en tegen een
eigen schema wordt gevalideerd. Toegestaan:

- gegevens: naam, taal, soort, adressen (alleen https, behalve K7), categorietoewijzing, instelvelden;
- zoeken: paden met vaste plaatshouders (`{{ .Keywords }}`, `{{ .Query.Season }}`, enz.) die door **vervanging uit een
  vaste lijst** worden ingevuld. Geen voorwaardelijke logica buiten een vaste set (`if`/`else` op aanwezigheid),
  geen lussen, geen functies buiten een vaste lijst van zuivere filters (`replace`, `trim`, `regexp` met begrensde
  uitdrukking, `dateparse` met vaste formaten, `urlencode`, `append`, `prepend`, `split` met index);
- uitlezen: CSS-selectoren op HTML, paden op JSON, XPath-loos pad op XML; per veld een selector + filters;
- inloggen: alleen `api_key`, vaste kop, of een **door de gebruiker aangeleverd cookie**. Een inlogformulier alleen
  als het geen challenge, CAPTCHA of tweede factor bevat.

Geweigerd (de definitie gaat in quarantaine met reden): elke vorm van script, een sjabloon dat buiten de vaste lijst
valt, een challenge-oplosser, een verzoek naar een andere host dan de gedeclareerde adressen, een reguliere
uitdrukking die de begrenzing overschrijdt (lengte, geneste herhaling), meer dan de toegestane aantallen velden,
selectoren of stappen.

Uitvoering van een definitie is een **interpretatie met een budget**: maximaal aantal stappen, maximale
verwerkingstijd, maximale invoergrootte, maximale uitvoer (aantal resultaten en tekens per veld). Overschrijding
breekt af met `definition_limit`.

**Toegestane HTML-indexers.** Alleen indexers met toegangsklasse K1, K2, K3 of K7 én zonder aanwijzing dat de
voorwaarden geautomatiseerd gebruik verbieden. De toegangsklasse staat in de catalogusregel en wordt bij elke
update opnieuw beoordeeld.

### 4.4 Genormaliseerd resultaatmodel

`NormalizedRelease` (bestaand) is het model. Het bevat al: protocol, bron, guid, NZB-id/message-id, infohash v1/v2,
media-id's, seizoen/aflevering/absoluut, categorie, grootte, codec/resolutie/HDR/DV, audio/ondertitels, retentie,
seeders, trackerstatus, zekerheid, TTL en vals-positiefvlaggen. Aanvullingen (alleen toevoegen, niets hernoemen):

| Veld | Type | Doel |
|---|---|---|
| `adapter` | tekst | welke adapter het resultaat leverde |
| `definition_version` | tekst of leeg | versie + SHA-256-prefix van de definitie |
| `native_categories` | lijst tekst | categorieën zoals de bron ze noemt (naast de standaard) |
| `access_class` | K1…K8 | voor Free-first en uitleg |
| `download_kind` | `nzb` / `torrent` / `magnet` / `resolve` | of er nog een resolutiestap nodig is |
| `match_basis` | `id` / `titel_jaar` / `titel` | hoe het resultaat bij de vraag past (voor de zekerheid) |
| `freshness_s` | getal | leeftijd bij de bron, voor de versheidsdimensie |

Ontdubbeling blijft op protocolidentiteit (`btih:`, `btmh:`, `mid:`, `nzb:`, guid per bron), nooit op titel.

### 4.5 Foutklassen

Bestaand: `ok`, `empty`, `timeout`, `error`, `category_error`, `skipped_cycle`, `skipped_scope`, `rate_limited`,
`backoff`, `auth_error`, `unavailable`. Nieuw: `quota_exhausted` (dagquotum op, met hersteltijd), `breaker_open`,
`parse_error` (antwoord gelezen, niet te begrijpen), `definition_limit`, `blocked_by_policy` (SSRF, toegangsklasse),
`challenge_required` (de bron vraagt een challenge: MSO stopt en meldt het), `too_large`.

Alleen `timeout`, `error` en `unavailable` tellen als storing van de bron. `auth_error`, `quota_exhausted` en
`challenge_required` leiden tot een item in "Wacht op jou", niet tot herhaling.

## 5. Autonomous Indexer Discovery Engine en beheer van gratis indexers

### 5.1 Vertrouwde catalogi

Een catalogus is een lijst met definities plus herkomst. Bronnen, in volgorde van vertrouwen:

1. **Meegeleverd**: de catalogus in de image, door ons samengesteld, met herkomstbestand.
2. **Eigen kanaal**: een door ons beheerd overzicht met versienummer en SHA-256 per bestand (Update Manager, §9).
3. **Door de beheerder toegevoegd**: een eigen catalogusadres of een los bestand; altijd `toestemming_nodig`.

Er is geen vrije ontdekking op internet (geen zoekmachine, geen crawlen): MSO ontdekt alleen binnen catalogi. Wat de
ontdekking wél zelf doet: vaststellen welke catalogusregels voor déze bibliotheek nut hebben en ze beproeven.

### 5.2 Herkomst en toegangsclassificatie (8 klassen)

Elke catalogusregel heeft precies één klasse; bij twijfel de strengste.

| Klasse | Naam | Betekenis | Wat MSO zelf mag |
|---|---|---|---|
| **K1** | Open | publiek, geen account, geen sleutel | toevoegen, beproeven, activeren, weer uitzetten |
| **K2** | Gratis account | gratis, open inschrijving; account maakt de gebruiker zelf | voorstellen; wacht op de sleutel of het cookie van de gebruiker |
| **K3** | Gratis met limiet | gratis account met dagquotum of beperkte functies | als K2; plant binnen het quotum |
| **K4** | Betaald | abonnement, VIP of eenmalige betaling | alleen adviseren met onderbouwing; nooit afsluiten of opzeggen |
| **K5** | Op uitnodiging | gesloten inschrijving | alleen tonen als mogelijkheid; geen actie |
| **K6** | Privé met verplichting | privétracker met ratio- of seedverplichting | alleen na keuze van de gebruiker; verplichtingen worden vergrendelde grenzen in het torrentbeleid |
| **K7** | Eigen beheer | door de gebruiker zelf gehost (bijv. eigen Spotweb) | alleen op een door de beheerder ingevoerd adres; LAN toegestaan |
| **K8** | Geblokkeerd | challenge/CAPTCHA vereist, voorwaarden verbieden geautomatiseerd gebruik, onbekende of onverenigbare licentie van de definitie, onbekende herkomst, of veiligheidsbezwaar | niets; niet in de catalogus te activeren |

De herkomstregel per catalogusregel staat in pariteit §5.3.

### 5.3 Workflow in 15 stappen

| # | Stap | Uitkomst | Modus waarin het mag |
|---|---|---|---|
| 1 | Catalogus laden | regels met herkomst | elke |
| 2 | Integriteit controleren (SHA-256, schema) | geldig of quarantaine | elke |
| 3 | Licentie en herkomst controleren | toegestaan of K8 | elke |
| 4 | Toegangsklasse vaststellen | K1…K8 | elke |
| 5 | Geschiktheid bepalen: protocol aanwezig (SABnzbd/qBittorrent gekoppeld), categorieën passen bij de bibliotheek, taal, scope `normal`/`anime` | kandidatenlijst | elke |
| 6 | Dubbelingen uitsluiten (zelfde bron al direct of via Prowlarr aanwezig) | opgeschoonde lijst | elke |
| 7 | Vereisten bepalen: niets (K1) of account/sleutel/betaling (K2–K6) | automatisch pad of inbox | elke |
| 8 | Inbox vullen: één item per ontbrekende handeling in "Wacht op jou" | open items | elke |
| 9 | Aanmaken in de stand `proef` (uit voor productiezoekvragen) | indexer in `direct_indexers` | beheermodus of hoger |
| 10 | Gezondheid en capabilities ophalen | geschikt of afgewezen met reden | elke (alleen lezen) |
| 11 | Schaduwzoeken: een begrensde steekproef van echte recente zoekvragen meedraaien zonder resultaten te gebruiken | metingen | automatisering aan |
| 12 | Beoordelen na de proefperiode (Scoring §6.4) | promoveren, verlengen of afwijzen | automatisering aan |
| 13 | Promoveren naar `actief` | doet mee in zoekprofielen | K1: Autopilot of `automatisch_veilig`; overig: na keuze |
| 14 | Blijven bewaken; bij verval terug naar `proef`, bij misbruik of nep-releases naar `quarantaine` | actuele stand | automatisering aan |
| 15 | Uitfaseren: uitzetten (nooit verwijderen) met reden en terugdraaimogelijkheid | `uit` | automatisering aan; verwijderen alleen door een beheerder |

Levenscyclus van een indexer: `ontdekt → wacht_op_jou → proef → actief → (quarantaine | uit)`. Elke overgang is een
auditregel; overgangen door de automatisering staan in "Wat MSO deed" met reden en effect.

### 5.4 Eén onboarding-voorkeur

De setup-wizard stelt precies één vraag over indexers, met drie antwoorden; alles wat daarna gebeurt volgt daaruit:

| Voorkeur | Betekenis |
|---|---|
| **Alleen gratis, regel het zelf** (standaard) | K1 wordt zelf beproefd en geactiveerd; K2/K3 komen als voorstel in de inbox; K4–K6 worden niet voorgesteld |
| **Gratis eerst, vertel me wanneer betalen loont** | als hierboven, plus onderbouwd advies voor K4 wanneer een gat aantoonbaar blijft |
| **Ik kies alles zelf** | er wordt niets beproefd of geactiveerd zonder keuze; alleen voorstellen |

De voorkeur is één instelling (`indexers.onboarding_preference`) en is later aan te passen.

### 5.5 Inbox "Wacht op jou"

Hergebruikt `overview/autopilot.waiting()`. Nieuwe soorten items, elk met wat er gevraagd wordt, waarom, wat het
oplevert (uit de metingen) en wat er gebeurt als je niets doet:

- **Account nodig** (K2/K3): "Maak zelf een account aan en plak hier de sleutel." MSO opent geen
  registratieformulier en vult niets in.
- **Sleutel of cookie verlopen**: bestaande indexer met `auth_error`.
- **Betaling overwegen** (K4): alleen bij de tweede voorkeur, met de berekening uit §13.
- **Quarantaine beoordelen**: een indexer of definitie staat vast.
- **Challenge gevraagd**: de bron vraagt iets wat MSO niet doet.

Eén beslissing is één regel; items van dezelfde indexer worden gebundeld.

### 5.6 Indexerkosten tegenover Usenet-providerkosten

Twee verschillende diensten, nooit op één hoop:

| | Indexer | Usenet-provider |
|---|---|---|
| Wat je koopt | het *vinden* van releases (NZB-bestanden, API-quotum) | het *downloaden* van artikelen (verbindingen, retentie, blokken) |
| In MSO | `sources.kind` = `nzb_indexer` / `torrent_indexer` / `spotweb` | `usenet_provider` / `block_account` |
| Meting | zoekopdrachten, unieke vondsten, vals-positief | artikelbeschikbaarheid, bijdrage, overlap |
| Free-first | gratis indexers eerst | buiten dit traject: providers blijven zoals `features/usenet` ze beoordeelt |

De UI toont ze in aparte blokken en de simulatie "wat als ik uitschakel" rekent ze apart door.

## 6. Multidimensionale Scoring Engine

### 6.1 Zeventien dimensies

Elke dimensie is een getal tussen 0 en 1 met het aantal waarnemingen erbij. Bron tussen haakjes.

| # | Dimensie | Bepaling |
|---|---|---|
| 1 | Beschikbaarheid | aandeel zoekvragen met antwoord (`search.ok` + `search.empty` tegenover storingen) |
| 2 | Responstijd | mediaan en p95 van `search.latency_ms`, afgebeeld zoals `latency_factor` (mild) |
| 3 | Vondstratio | aandeel zoekvragen met minstens één bruikbaar resultaat |
| 4 | Unieke bijdrage | aandeel vondsten dat geen andere actieve bron had (na ontdubbeling) |
| 5 | Vals-positief | 1 − aandeel verzendingen dat als `false_positive` eindigde |
| 6 | Downloadsucces | aandeel verzendingen dat in `download_outcomes` met succes eindigde |
| 7 | Nep-releases | 1 − aandeel resultaten geweigerd door `releasegate` |
| 8 | Versheid | hoe snel een nieuwe release bij de bron staat (verschil met de eerste bron) |
| 9 | Diepte/retentie | aandeel vondsten bij vragen naar oud materiaal |
| 10 | Metagegevenskwaliteit | aandeel resultaten met id, grootte, categorie en taal ingevuld |
| 11 | Categorie-juistheid | aandeel resultaten waarvan de categorie bij de vraag past |
| 12 | Id-ondersteuning | aandeel id-zoekvragen dat zonder terugval is beantwoord |
| 13 | Quotumruimte | resterend dagquotum en limiet tegenover het verbruik |
| 14 | Stabiliteit | 1 − genormaliseerd aantal statuswisselingen en open stroomonderbrekers |
| 15 | Auth-rust | 1 − frequentie van `auth_error`/verlopen sleutel |
| 16 | Kosten | 1 voor gratis; anders kosten per unieke bruikbare vondst, afgebeeld op 0–1 |
| 17 | Veiligheid en herkomst | TLS, geldige definitie, herkomst volledig, geen quarantainegeschiedenis |

### 6.2 Scores per categorie

Naast de totaalscore een score per doelgroep, elk met eigen waarnemingen: **Films**, **Series**, **Animefilms**,
**Animeseries**, **4K**, **Oud** (ouder dan een instelbare grens, standaard 5 jaar), **Nieuw** (jonger dan 30 dagen)
en **Audiotalen** (per vereiste taal uit `search.required_languages`, standaard Nederlands en Engels). De eerste
vier volgen de bibliotheekcategorieën `movies`, `tv`, `movies-anime`, `tv-anime`. Een zoekprofiel gebruikt de score
van de categorie van de vraag, niet het totaal.

### 6.3 Betrouwbaarheidsinterval

Voor elke verhouding (dimensies 1, 3–7, 9–12) met `s` successen uit `n` waarnemingen:

- **Krimp naar het gemiddelde (Bayesiaans).** Voorverdeling Beta(α₀, β₀) met het gemiddelde van de bronnen van
  dezelfde soort en categorie en gewicht α₀+β₀ = 10. Geschatte waarde: `(s + α₀) / (n + α₀ + β₀)`.
- **Ondergrens (Wilson).** Met `p = (s + α₀)/(n + α₀ + β₀)`, `m = n + α₀ + β₀` en `z = 1,645` (eenzijdig 95 %):
  `onder = (p + z²/2m − z·√(p(1−p)/m + z²/4m²)) / (1 + z²/m)`.
- **Rangschikken gebeurt op de ondergrens**, niet op het gemiddelde: een bron met weinig metingen kan een hoge
  schatting hebben maar staat lager tot hij zich bewezen heeft. Beide getallen en `n` worden getoond.

Dit is gesloten rekenwerk met de standaardbibliotheek; er komt geen rekenpakket bij. De bestaande grens "minder dan
5 metingen → geen score" blijft als weergaveregel ("onvoldoende gegevens").

Totaalscore: gewogen meetkundig gemiddelde van de ondergrenzen, met gewichten als instellingen
(`scoring.weights.*`); betrouwbaarheid weegt zwaarder dan snelheid, zoals nu.

### 6.4 Gecontroleerde proefperiode

- Een nieuwe indexer staat in `proef`: hij krijgt een **begrensd deel** van het verkeer (standaard hooguit 10 % van
  de zoekvragen, hooguit een instelbaar aantal per dag) en zijn resultaten worden in schaduw gemeten.
- Verkenning en benutting: per zoekvraag is er een klein verkenningsbudget voor proefbronnen; de keuze gaat naar de
  proefbron met het breedste interval (meeste te leren).
- Einde proef: minstens 14 dagen **en** minstens 50 zoekvragen. Promotie als de ondergrens van vondstratio en
  beschikbaarheid boven de drempel ligt en vals-positief en nep-releases eronder. Anders verlengen (één keer) of
  afwijzen met reden.
- Een bron met een open stroomonderbreker of quarantaine promoveert nooit.

### 6.5 Uitlegbaarheid

Elke score heeft een uitlegobject: per dimensie de waarde, de ondergrens, `n`, het venster en één zin in gewone
taal; plus de drie dimensies die de totaalscore het meest drukken en wat er zou veranderen. De uitleg wordt
deterministisch opgebouwd (`scoring/explain.py`); de opt-in AI-adviseur mag hem herformuleren maar verandert geen
getal en geen beslissing.

## 7. Intelligent Search Orchestrator

### 7.1 Zeven zoekprofielen

De namen en waarden zijn die van de zoekorchestrator (`search_orchestrator/profiles.py`, spoor S6); dat bestand is
de bron, deze tabel de samenvatting.

| Profiel (sleutel) | Wanneer | Bronkeuze | Budget |
|---|---|---|---|
| **Snelste resultaat** (`snelste_resultaat`) | zo snel mogelijk een bruikbaar antwoord | beste 6, nadruk op latentie en beschikbaarheid; stopt bij de eerste vondst | 6 s, 8 verzoeken |
| **Beste kwaliteit** (`beste_kwaliteit`) | de beste release telt, niet de snelste | beste 10 op resultaat- en downloadkwaliteit; wacht alle antwoorden af | 20 s, 14 verzoeken |
| **Maximale dekking** (`maximale_dekking`) | zo veel mogelijk verschillende vondsten | beste 16, ook bronnen in proef; ruime terugval | 30 s, 24 verzoeken |
| **Laagste kosten** (`laagste_kosten`) | Free-first | eerst gratis bronnen; betaalde alleen als dat te weinig oplevert | 20 s, 12 verzoeken |
| **Minimaal API-verbruik** (`minimaal_api_verbruik`) | quotum sparen | één bron tegelijk, stopt bij de eerste vondst, laat quotum staan; lange cache | 20 s, 3 verzoeken |
| **Gebalanceerd** (`gebalanceerd`) | de standaard: de UI en de eigen feeds (`/newznab/api`, `/torznab/api`) | de best scorende 8 voor de doelgroep, plus één verkenning | 12 s, 12 verzoeken |
| **Herstelzoekopdracht** (`herstelzoekopdracht`) | de Recovery Engine zoekt een vervanger | breed, ook het andere protocol; MediaGuard beslist over de kwaliteit | 45 s, 20 verzoeken, geen cache |

Een vraag zonder tekst en zonder id (RSS-volgen van Sonarr/Radarr, de proef van een afnemer) loopt niet door een
profiel: de zoekdienst haalt per indexer de nieuwste releases op via `adapter.rss` (`search/native.py`). Het
standaardprofiel is de instelling `orchestrator.default_profile`.

### 7.2 Planning

1. Kandidaten = actieve bronnen met passend protocol, scope en categorie (bestaande regels `_protocol_ok`,
   `_scope_ok`, bron-graaf).
2. Uitsluiten: stroomonderbreker open, quotum op, backoff, "eigen keuze" van de eigenaar.
3. Rangschikken op de categoriescore (ondergrens) van het profiel.
4. Kiezen: de beste K (per profiel instelbaar) plus het verkenningsbudget.
5. Uitvoeren met de gelijktijdigheidsregels hieronder; vroeg stoppen als het profiel dat toestaat en er genoeg
   resultaten van voldoende kwaliteit zijn.
6. Samenvoegen, ontdubbelen, kwaliteit en nep-releasecontrole, rangschikken; per bron een `SourceReport`.

### 7.3 Adaptieve gelijktijdigheid, quotum, onderbrekers, backoff

- **Gelijktijdigheid**: een globale grens (standaard 16 gelijktijdige uitgaande verzoeken) en een grens per host
  (standaard 2). De globale grens past zich aan (optellen bij rust, halveren bij oplopende time-outs of
  geheugendruk), binnen een vast minimum en maximum.
- **Quotumbewust**: een verzoek gaat alleen uit als er ruimte is in `indexer_usage`; achtergrondprofielen laten een
  reserve voor interactief en automatisch.
- **Stroomonderbreker per bron**: dicht → open na N opeenvolgende storingen of een storingsaandeel boven de drempel
  in het venster → na de wachttijd halfopen (één proefverzoek) → dicht bij succes. Bouwt voort op
  `consecutive_failures`/`backoff_until`.
- **Exponentiële backoff met spreiding**: basis × 2ⁿ, begrensd (standaard 1 minuut tot 6 uur); `Retry-After` van de
  bron gaat voor. **Geen** herhaling binnen één zoekactie behalve één keer bij een verbindingsfout vóór de eerste
  byte.

### 7.4 Koppelen op IMDb/TMDb/TVDb

Volgorde: zoeken op het id dat de bron ondersteunt (uit de capabilities) → anders titel + jaar (film) of titel +
seizoen/aflevering dan wel absoluut nummer (anime) → resultaat krijgt `match_basis` en een lagere zekerheid bij
terugval. Een resultaat met een **ander** id dan gevraagd wordt verworpen. Titelvarianten komen uit de vraag van
Sonarr/Radarr; MSO haalt geen metagegevens bij externe diensten op.

### 7.5 Samenwerking met de Recovery Engine

`features/recovery/candidates.py` en `fallback.py` vragen kandidaten aan de zoekdienst; die gebruikt het profiel
**Herstel**. De bestaande grenzen blijven: eigen quotum, MediaGuards live quotum met reserve, idempotentie per item,
geen `retry-relaxed`. **MediaGuard houdt de eindbeslissing**: MSO vraagt een herzoek via de officiële route of
stuurt, in gekoppelde modus, een kandidaat naar de aparte categorie `mso-<categorie>`; het importeert niets.

## 8. Gegevensmodel

Bestaande tabellen blijven; wijzigingen zijn toevoegingen met volledige `down`. Nummerblokken per spoor staan in de
checklist.

| Tabel | Soort | Inhoud |
|---|---|---|
| `direct_indexers` | uitbreiden | `adapter` (vervangt de vaste lijst in `kind`), `definition_id`, `access_class`, `lifecycle`, `auth_kind`, `origin` (`handmatig`/`ontdekking`/`migratie`), `trial_until` |
| `indexer_definitions` | nieuw | id, versie, SHA-256, schema-versie, inhoud, toestand (`staged`/`canary`/`actief`/`quarantaine`/`ingetrokken`), herkomstvelden |
| `indexer_catalog` | nieuw | catalogusregel: definitie, toegangsklasse, talen, protocollen, categorieën, reden van de klasse |
| `indexer_breakers` | nieuw | stand, teller, `open_until`, laatste reden |
| `indexer_scores` | nieuw | per bron × categorie × dimensie: waarde, ondergrens, `n`, venster, berekend op |
| `indexer_trials` | nieuw | begin, einde, verkeer, uitkomst, reden |
| `definition_updates` | nieuw | update-ronde: van/naar-versie, fase, uitslag, terugvalreden |
| `prowlarr_migrations` | nieuw | migratieloop: stap, toestand, momentopname vooraf, terugvalgegevens |

Back-up: `indexer_catalog` en de inhoud van `indexer_definitions` zijn opnieuw op te halen en gaan zonder data in de
dump (bestaand mechanisme voor refetchbare tabellen), mét versie en SHA-256 zodat na herstel dezelfde versie wordt
teruggehaald en gecontroleerd. Scores, proeven, onderbrekers en migratielopen gaan wel mee.

## 9. Indexer Definition Update Manager

| Onderdeel | Ontwerp |
|---|---|
| **Versiebeheer** | elke definitie heeft een oplopend versienummer en SHA-256; de vorige werkende versie blijft bewaard (minstens 2 terug) |
| **Integriteit** | een overzichtsbestand met per definitie naam, versie en SHA-256; het overzicht zelf wordt gecontroleerd tegen een SHA-256 die via het vertrouwde kanaal komt (bij de meegeleverde catalogus: in de image). Een afwijking weigert de hele ronde |
| **Schema-validatie** | tegen het eigen schema van de veilige subset; een onbekend veld is een weigering, geen waarschuwing |
| **Statische controle** | adressen (alleen https, publiek), aantal en begrenzing van uitdrukkingen, geen verboden constructies |
| **Gefaseerde uitrol** | `staged` (gedownload, gevalideerd) → `canary` (alleen de zoekproef en een klein deel van het verkeer, standaard 24 uur) → `actief` |
| **Quarantaine** | een definitie die de validatie niet haalt, in de kanariefase slechter presteert, of nep-releases oplevert, gaat naar `quarantaine` en wordt niet meer gebruikt; één item in "Wacht op jou" |
| **Automatische terugval** | zakt na een update de ondergrens van beschikbaarheid of vondstratio onder de waarde van vóór de update (met marge), of komt er `parse_error` boven de drempel, dan wordt de vorige versie weer `actief`; audit `definition.rollback` |
| **Cadans** | dagelijkse taak met idempotentiesleutel per dag; nooit tijdens een open noodrem; pauze respecteren |
| **Modus** | ophalen en valideren mag in elke modus (alleen eigen opslag); activeren van een nieuwe versie volgt de automatiseringsmodus |

Er wordt geen wijzigingsset gebruikt voor definities: het is eigen toestand van MSO, geen schrijfactie naar een
extern systeem. Audit en terugval zijn er wel.

## 10. ADR — integratie met MediaGuard Ultimate

### 10.1 Wat de MediaGuard-code werkelijk doet (gelezen op commit `dfcbf39`)

1. **Drie standen.** `provisioning/store.py`: `ProvisioningConfig.indexer_mode` is `none`, `prowlarr` of `direct`.
2. **Stand `prowlarr`** (`provisioning/prowlarr_sync.py::plan_prowlarr`): MediaGuard registreert elke
   Sonarr/Radarr-instantie als *Application* in Prowlarr (naam met eigen voorvoegsel, `syncLevel` `fullSync` of
   `addOnly`, synccategorieën uit `templates.py`), maakt de tags `anime` en `normal` aan, zet die tags op de
   Prowlarr-indexers (`manage_indexer_tags`, bereik per indexer of afgeleid uit de naam) en start
   `ApplicationIndexerSync`. De gebruikte Prowlarr-routes (`provisioning/prowlarr.py`): `GET system/status`,
   `GET|POST|PUT applications` (+ `applications/schema`), `GET|POST tag`, `GET indexer`, `PUT indexer/{id}`,
   `POST command`. Daarbij stuurt MediaGuard de **API-sleutel van elke fork** naar Prowlarr (`app_fields`: `apiKey`).
3. **Stand `direct`** (`provisioning/engine.py::plan_indexers`): MediaGuard zet zélf Newznab-/Torznab-indexers in
   Sonarr/Radarr op basis van `IndexerCfg` (naam, `implementation` Newznab of Torznab, `base_url`, `api_path`,
   bereik, categorieën, `minimum_seeders`, sleutel in MediaGuards eigen geheimopslag). Categorieën: Sonarr
   5030/5040/5045 en anime 5070; Radarr 2000/2040/2045/2060 en voor anime ook 5070. De vlaggen RSS/automatisch
   zoeken staan uit bij schaduw- of pauzestand (`indexer_flags`). MediaGuards eigen afwijkingscontrole herstelt
   deze indexers.
4. **Opruimregels.** `plan_indexers` laat indexers waarvan de naam op `(Prowlarr)` eindigt altijd ongemoeid.
   `migration/aftercare.py::prune_dead_prowlarr_indexers` verwijdert zulke indexers alleen als de stand `prowlarr`
   is, Prowlarr bereikbaar is en de indexer daar niet meer bestaat.
5. **MediaGuard zoekt zelf nooit via Prowlarr.** Zoeken loopt via Sonarr/Radarr; Prowlarr komt alleen voor in
   inrichting en migratie (`provisioning/`, `migration/`), plus teksten en een testroute
   (`provisioning/api.py`: Prowlarr-test en `/indexers/test`, die de fork een indexer laat bevragen).

Aan de MSO-kant bestaat de tegenhanger al: `/newznab/api` en `/torznab/api` met consumentsleutels, limieten,
categorie-afleiding naar de vier bibliotheekcategorieën (`media_category_for`), een tekstloze RSS-vraag die alleen
door eigen bronnen wordt beantwoord (`readiness.py`) en het ondoorzichtige downloadtoken.

### 10.2 De vier strategieën

| | A — native MSO-stand in MediaGuard | B — Prowlarr-compatibiliteitslaag in MSO | C — MSO-feeds rechtstreeks in Sonarr/Radarr via MediaGuards stand `direct` | D — B + C + minimale native herkenning |
|---|---|---|---|---|
| Wat het is | nieuwe `indexer_mode` "mso" met eigen client en UI in MediaGuard | MSO bootst de Prowlarr-routes na; MediaGuard blijft in stand `prowlarr` en wijst naar MSO | MediaGuard krijgt twee `IndexerCfg`-regels (Newznab en Torznab) die naar MSO wijzen | C als gegevenspad, een beperkte compat-laag ernaast, en later een kleine herkenning in MediaGuard |
| Wijziging in MediaGuard | groot: opslag, planner, API, UI, migratie, tests | geen code, wel misleidend: MediaGuard denkt met Prowlarr te praten | **geen code**: alleen configuratie via de bestaande inrichting | geen voor het begin; later klein en optioneel |
| Onderhoudbaarheid | twee repos bewegen samen; raakt de afhankelijkheidskaart | hoog onderhoud: een vreemde API volgen die per versie verschuift | laag: beide kanten bestaan en zijn getest (`plan_indexers`, `newznab_server`) | laag tot middel, afhankelijk van hoe breed B wordt |
| Veiligheid | goed te maken, maar nieuw oppervlak in MediaGuard | **slecht**: MediaGuard stuurt de API-sleutels van de forks naar "Prowlarr"; die komen dan in MSO terecht, en MSO moet in Sonarr/Radarr gaan schrijven | goed: MSO krijgt geen sleutels van de forks en schrijft er niet; de forks krijgen één consumentsleutel van MSO | als C, mits de compat-laag alleen leest |
| Compatibiliteit | alleen met een nieuwe MediaGuard | met elke MediaGuard, zolang de nabootsing klopt | met elke MediaGuard die de stand `direct` heeft (aanwezig op de gelezen commit); ook zonder MediaGuard bruikbaar (feeds met de hand in Sonarr/Radarr) | als C |
| Dubbele reconciliatie | één inrichter (MediaGuard) | **twee**: MSO zou indexers naar de forks moeten synchroniseren terwijl MediaGuards afwijkingscontrole dezelfde forks bewaakt | **één**: alleen MediaGuard schrijft in de forks | één, mits B niet schrijft |
| Kringzoekopdrachten | beheersbaar | risico: nabootsing van "zoek via Prowlarr" kan terug bij MSO komen | keten is recht: fork → MSO-feed → bron; MSO vraagt nooit de fork of MediaGuard terug binnen een zoekvraag | als C |
| Minimale wijziging MediaGuard | nee | ja | **ja** | ja |
| Zwak punt | duur en traag | sleutelstroom en dubbele inrichter | de forks zien één samengevoegde indexer per protocol: instellingen per indexer (prioriteit, seeders) liggen in MSO, niet in de fork; valt MSO uit, dan valt die ene indexer uit | reikwijdte kan uitdijen |

### 10.3 Besluit

**Gekozen: strategie C als enig gegevens- en inrichtingspad, met uit D alleen twee begrensde, optionele
aanvullingen. A en het schrijvende deel van B worden afgewezen.**

Bindend:

1. **Gegevenspad.** Sonarr/Radarr bevragen MSO via `/newznab/api` en `/torznab/api`. MediaGuard zet die twee
   indexers in de forks met zijn bestaande stand `direct`. Er komt **geen** wijziging in de broncode van MediaGuard
   voor dit traject.
2. **Eén inrichter.** Alleen MediaGuard schrijft in Sonarr/Radarr. MSO krijgt geen API-sleutels van de forks, bouwt
   geen app-sync en geen *Applications* (pariteit F-30, F-31).
3. **Eén sleutel per afnemer.** De beheerder maakt in MSO een consument aan (`newznab_consumers`) en voert die
   sleutel in MediaGuards inrichting in; MSO schrijft niet in MediaGuard (`ALLOWED_WRITES` blijft ongewijzigd).
   MSO toont wel een kant-en-klare, idempotente configuratiepreview (twee regels: naam, soort, adres, pad), zoals
   het nu al doet voor de Prowlarr-registratie.
4. **Bereik en categorieën.** De twee regels krijgen het bereik "beide"; MSO scheidt anime en normaal zelf aan de
   hand van de gevraagde categorieën (5070 → anime). De naam van de regels bevat geen woord uit MediaGuards
   anime-herkenning, zodat het bereik niet onbedoeld op "anime" springt.
5. **Geen kring.** Een zoekvraag die via de feed binnenkomt, gaat nooit naar Prowlarr (bestaande regel), nooit naar
   MediaGuard en nooit naar Sonarr/Radarr. Het herzoek van de Recovery Engine (`POST /wanted/{id}/search`) is een
   *nieuwe* keten met eigen idempotentie en quotum; de feedvraag die daaruit volgt, start geen herstel
   (bedreigingsmodel, punt 16).
6. **Optionele aanvulling 1 (uit B, P2, standaard uit):** een **alleen-lezen** deel van de Prowlarr-API
   (`system/status`, `indexer`, `tag`, `health`) voor afnemers die alleen willen kijken. Elke schrijfroute antwoordt
   met een weigering. Alleen bouwen als een afnemer het aantoonbaar nodig heeft.
7. **Optionele aanvulling 2 (native herkenning, buiten dit traject):** MediaGuard kan later MSO bij naam herkennen
   (bijv. de twee regels met één knop invullen). Dat is een eigen taak in de MediaGuard-repo, klasse "raakt andere
   repos", en **geen voorwaarde** voor de vervanging.

### 10.4 Gevolgen

- **Geaccepteerd nadeel:** Sonarr/Radarr zien per protocol één indexer. Prioriteit, minimum seeders en uitsluiting
  per bron regelt MSO (scores, feedfilters per consument). Valt MSO uit, dan zetten de forks die indexer tijdelijk
  uit; de gezondheidscontrole van de image en de koppelingsbewaking moeten dat zichtbaar maken.
- **Overgang:** zolang Prowlarr nog *Applications* heeft, blijft het zelf indexers naar de forks sturen, ook nadat
  MediaGuard naar `direct` is gezet (MediaGuard laat `(Prowlarr)`-indexers dan staan en ruimt ze niet meer op). De
  Migration Assistant maakt dat zichtbaar en geeft de handeling aan de eigenaar (§11, stap 10); MSO verwijdert of
  wijzigt in Prowlarr niets buiten zijn eigen registratie.
- **Afhankelijkheidskaart:** de interface MSO↔MediaGuard verandert van aard (MSO wordt indexerbron voor de forks).
  De wijziging van `INTEGRATION_MEDIAGUARD.md` en van het projectoverzicht hoort bij golf 3, met de
  integratie-reviewer.

## 11. Prowlarr Migration Assistant

Doel: van "MSO naast Prowlarr" naar "MSO zonder Prowlarr", in kleine, omkeerbare stappen. **Prowlarr wordt nooit
automatisch verwijderd, gestopt of leeggemaakt.** Een verse installatie zonder Prowlarr slaat deze assistent
volledig over en werkt volledig.

### 11.1 Dertien stappen

| # | Stap | Schrijft waar | Omkeren |
|---|---|---|---|
| 1 | Voorcontrole: versies, modus, noodrem, vrije ruimte, back-up vers | nergens | — |
| 2 | Momentopname: automatische back-up van MSO (`backups.py`) en een alleen-lezen inventaris van Prowlarr (indexers, tags, status, statistiek; bestaand `sync_sources`) | MSO | back-up terugzetten |
| 3 | Koppelen: per Prowlarr-indexer de native tegenhanger zoeken (generiek Newznab/Torznab → direct; definitie → catalogus; geen tegenhanger → "blijft achter") | MSO | regel wissen |
| 4 | Toegang classificeren en geheimen: MSO neemt **geen** geheimen uit Prowlarr over (de API maskeert ze); per indexer een inbox-item "voer de sleutel in" | MSO (inbox) | items sluiten |
| 5 | Native indexers aanmaken in de stand `proef` | MSO | uitzetten |
| 6 | Schaduwvergelijking: dezelfde zoekvragen via Prowlarr en native; verschilrapport per indexer en per categorie | MSO (metingen) | — |
| 7 | Poort: doorgaan alleen als de native vondsten per categorie minstens gelijk zijn (binnen het interval) of de eigenaar het gat accepteert | — | — |
| 8 | Native indexers activeren; Prowlarr blijft als bron aan | MSO | terug naar `proef` |
| 9 | Feeds klaarzetten: consument aanmaken, preview van de twee regels voor MediaGuards stand `direct`; de eigenaar voert ze in MediaGuard in | MSO (consument); MediaGuard door de eigenaar | consument intrekken; eigenaar zet de stand terug |
| 10 | Dubbel pad opheffen: de eigenaar zet in Prowlarr de synchronisatie naar de forks uit (of zet de *Applications* op "uit"); MSO controleert alleen-lezen of het zo is | Prowlarr, door de eigenaar | eigenaar zet het weer aan |
| 11 | Prowlarr als zoekbron in MSO uitzetten (`search.prowlarr_enabled` uit) en MSO's eigen registratie in Prowlarr terugdraaien via de bestaande wijzigingsset | MSO; Prowlarr alleen de eigen registratie | instelling aan; registratie opnieuw voorstellen |
| 12 | Observatieperiode (standaard 14 dagen): doelenkaart en verschilmeting; bij terugval automatisch terug naar stap 8 (Prowlarr weer als bron) | MSO | — |
| 13 | Afsluiten: Prowlarr-koppeling in MSO op "niet gebruikt"; advies dat Prowlarr gestopt kán worden. Stoppen of verwijderen doet de eigenaar zelf | MSO | koppeling weer inschakelen |

### 11.2 Terugval

- Elke stap legt in `prowlarr_migrations` vast wat hij deed en hoe het terug moet; terugval loopt de stappen in
  omgekeerde volgorde af en raakt alleen wat MSO zelf deed.
- De stappen 9 en 10 zijn handelingen van de eigenaar in MediaGuard en Prowlarr; de terugval geeft daarvoor een
  precieze instructie en controleert alleen-lezen of het gebeurd is.
- De automatische terugval in stap 12 doet alleen MSO-interne dingen (Prowlarr weer als bron). Hij wijzigt niets in
  MediaGuard of de forks.
- Onderbroken migratie (crash, herstart): de taak hervat bij de laatste vastgelegde stap (bestaand taakmechanisme);
  een halve stap wordt eerst nagelezen.

## 12. Autopilot-onderhoud

Nieuw gebied `indexers` in de bestaande automatisering (per gebied aan/uit, uurlimiet, afkoeling, noodrem, eigen
keuze, "Wat MSO deed").

| Handeling | Risicoklasse | Autopilot |
|---|---|---|
| K1-bron beproeven en activeren | `automatisch_veilig` | ja |
| Bron uitzetten bij aanhoudende storing (nooit de laatste werkende van een protocol) | `automatisch_veilig` | ja |
| Bron weer aanzetten na herstel (na een proefverzoek met goed antwoord) | `automatisch_veilig` | ja |
| Spiegel wisselen binnen de definitie | `automatisch_veilig` | ja |
| Definitie bijwerken, kanarie, terugval | `automatisch_veilig` | ja |
| Limieten verlagen na `rate_limited` | `automatisch_veilig` | ja |
| Limieten verhogen | `advies` | nee |
| Bron in quarantaine zetten | `automatisch_veilig` (uitzetten is omkeerbaar) | ja |
| Bron uit quarantaine halen | `toestemming_nodig` | nee |
| Bron verwijderen | `toestemming_nodig`, alleen beheerder | nooit |
| Sleutel of cookie invoeren, account maken, betalen | handeling van de eigenaar | nooit |
| K2–K6 activeren | na keuze van de eigenaar | nee |

Vaste taken: gezondheid (elke 15 minuten per bron, gespreid), capabilities (dagelijks), scores (elk uur, bestaand
`indexers.reliability`), proefbeoordeling (dagelijks), definitie-update (dagelijks), catalogus (wekelijks),
opruimen van verlopen `release_cache` (bestaand).

De noodrem (`autopilot_hold`) stopt alle automatische handelingen hierboven; controles en voorstellen lopen door.

## 13. Free-first Cost Optimizer

Bouwt op `features/costs`. De huidige regel `is_free_source` (alleen publieke torrent-indexer is gratis) wordt
vervangen door de toegangsklasse: K1, K2, K3 en K7 zijn gratis; K4 is betaald; K5/K6 vragen geen geld maar wel een
verplichting en worden apart getoond.

Regels:

1. **Gratis eerst.** Het profiel Laagste kosten (`laagste_kosten`) vraagt eerst gratis bronnen; een betaalde bron wordt alleen bevraagd als de
   gratis ronde niets bruikbaars gaf (bruikbaar = door de kwaliteitspoort).
2. **Meerwaarde meten, niet aannemen.** Per betaalde indexer: unieke bruikbare vondsten in het venster, kosten per
   unieke vondst, en de onzekerheid (interval). Geen meting → geen uitspraak.
3. **Advies, nooit handelen.** "Deze betaalde indexer leverde in 90 dagen N unieke vondsten; zonder hem had je M
   items gemist (tussen M₁ en M₂)." Opzeggen of afsluiten doet de eigenaar; de vergrendelde grens "nooit automatisch
   abonnementen opzeggen" blijft.
4. **Gat aantonen vóór betalen aanraden.** Een K4-advies komt er alleen als het gat (gemiste items per categorie)
   boven een drempel ligt, minstens één proefperiode aanhoudt en de catalogus een K4-bron heeft die de categorie
   dekt. Het advies noemt de onzekerheid en is nooit een garantie.
5. **Indexer en provider gescheiden** (§5.6): de optimizer raakt geen Usenet-providers.
6. **Quotum als kostenpost.** Bij K3 telt het dagquotum als schaarste: de planner besteedt het aan de profielen met
   de meeste opbrengst.

## 14. UI (Peil) en API

- **Schermen**: de bestaande schermen "NZB-indexers" en "Torrent-indexers" krijgen de native engine; nieuw zijn
  "Ontdekken" (catalogus, toegangsklasse, proef), "Definities" (versie, fase, quarantaine) en "Prowlarr-overstap".
  "Wacht op jou" en "Wat MSO deed" blijven de enige plekken voor handelingen en verslag.
- **Peil**: alleen bestaande Peil-onderdelen en -tokens; nieuwe UI-teksten in het Nederlands; tabellen met de
  bestaande tabelschakelaar; de vier schermbreedtes van de huidige E2E.
- **API** (`/api/v1`, bestaande conventies en rollen): `indexers/engine/*` (viewer lezen, admin wijzigen, operator
  testen), `discovery/*`, `scoring/*` (viewer), `definitions/*` (viewer lezen, admin vrijgeven uit quarantaine),
  `prowlarr-migration/*` (admin). Dure routes krijgen een eigen limiet per persoon, zoals de routes van 1.6.0.
- **Alles-in-één-image**: geen nieuw proces. De worker draait de nieuwe taken; de meegeleverde catalogus zit als
  alleen-lezen bestanden in de image. Het Custom App-manifest verandert alleen als er een middelenlimiet moet
  wijzigen (§15), en dan via de vaste volgorde voor het manifest.

## 15. Prestaties en middelen

Alle getallen hieronder zijn **streefwaarden voor de simulatie**, geen metingen.

### 15.1 Schaal

| Gesimuleerde indexers | Verwacht gedrag | Bronnen per zoekvraag | Streefwaarde p95 interactief | Streefwaarde extra geheugen worker |
|---|---|---|---|---|
| 10 | alles bevragen | ≤ 10 | ≤ 5 s | ≤ 50 MiB |
| 50 | selectie op score | ≤ 16 | ≤ 6 s | ≤ 80 MiB |
| 100 | selectie + verkenning | ≤ 16 | ≤ 6 s | ≤ 100 MiB |
| 250 | selectie; gezondheid gespreid | ≤ 16 | ≤ 7 s | ≤ 150 MiB |
| 500 | selectie; catalogus grotendeels `ontdekt`/`uit` | ≤ 16 | ≤ 8 s | ≤ 200 MiB |

Kern: het aantal bronnen **per zoekvraag** groeit niet mee met het aantal indexers. De selectie (beste K plus
verkenning) houdt het verkeer en het geheugen begrensd; de rest van de indexers kost alleen achtergrondwerk.

### 15.2 Ontwerpkeuzes

- **Gelijktijdigheid**: de bestaande draadgebaseerde uitwaaiering van de zoekdienst blijft; er komt geen tweede
  uitvoeringsmodel. Grens globaal 16, per host 2 (§7.3).
- **Geheugen**: gestreamd lezen met harde grenzen (§4.2); resultaten per bron begrensd (bestaand
  `search.per_source_limit`); HTML- en YAML-verwerking met een grens op invoer en knopen.
- **Database**: scores worden per uur berekend uit `observations_hourly`, niet per zoekvraag; `indexer_scores` heeft
  hooguit bronnen × 9 categorieën × 17 dimensies rijen (bij 500 bronnen ongeveer 76 500). Ruwe waarnemingen vallen
  onder de bestaande bewaartermijnen.
- **Achtergrondwerk**: gezondheidscontroles gespreid over het interval (bij 500 bronnen en 15 minuten: gemiddeld
  minder dan één per seconde); taken met idempotentiesleutel per tijdvak.
- **Cache**: RSS-antwoorden kort (standaard 5 minuten) per bron en categorie; capabilities een dag; definities
  eenmaal geladen en gecompileerd per versie.
- **Middelenlimieten van de image**: uitgangspunt is dat de huidige limieten volstaan tot 100 indexers; daarboven
  beslist de meting.

### 15.3 Proef

Een simulator (`apps/mocks`) levert N indexers met instelbaar gedrag (traag, storend, quotum, groot antwoord). De
prestatieproef draait de vijf schalen met een vaste set zoekvragen en legt p50/p95, piekgeheugen, aantal uitgaande
verzoeken en databasegrootte vast in `docs/test-evidence/`. De proef is een zware run en gaat via het testslot.

## 16. NIET GEVALIDEERD en open punten

**NIET GEVALIDEERD**

- Er is niets gebouwd of gedraaid. Geen enkele handtekening, tabel of streefwaarde hierboven is beproefd.
- De MediaGuard-feiten in §10.1 komen uit het lezen van de code op commit `dfcbf39`; ze zijn niet tegen een
  draaiende MediaGuard, Sonarr of Radarr gecontroleerd. Met name: hoe Sonarr/Radarr reageren op één samengevoegde
  indexer (RSS-cadans, tijdelijk uitzetten na fouten, paginering) en of de test van een nieuwe indexer in de forks
  met MSO's tekstloze antwoord tevreden is.
- Het gedrag van Prowlarr (API, synchronisatie, maskering van geheimen) is niet tegen een draaiende Prowlarr
  gecontroleerd.
- De veilige Cardigann-subset is niet getoetst aan echte definities: onbekend is welk deel van de bestaande
  definities erin past.
- De prestatiecijfers zijn streefwaarden; er is niet gemeten.
- Geen controle op een echte NAS, met echte indexers, accounts of providers.

**Open punten (besluit van de eigenaar of nader onderzoek)**

| # | Punt | Aanbeveling |
|---|---|---|
| O-1 | Licentie van Jackett en van de definitieverzameling (pariteit §5.2) | eerst nalezen; tot dan geen overname |
| O-2 | Nieuwe afhankelijkheden voor YAML en HTML-selectoren | zuivere Python-pakketten, vastgepind met hash; geen pakket met eigen C-parser voor onvertrouwde HTML |
| O-3 | Eén samengevoegde feed per protocol, of ook een feed per bereik | beginnen met één per protocol; uitbreiden alleen als de stackproef een probleem laat zien |
| O-4 | Standaardwaarde van de onboarding-voorkeur | "Alleen gratis, regel het zelf" |
| O-5 | Opruimen van achtergebleven `(Prowlarr)`-indexers in de forks na de overstap | handeling van de eigenaar, met instructie; een hulp daarvoor in MediaGuard is een aparte taak |
