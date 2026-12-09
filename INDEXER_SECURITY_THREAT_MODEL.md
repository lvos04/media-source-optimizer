# Dreigingsmodel — Native Indexer Engine

**Status: Bezig** (Fase 0, bindend ontwerp; er is in deze fase geen code gewijzigd en niets gedraaid).

Bijbehorend: `INDEXER_ENGINE_ARCHITECTURE.md` (ontwerp), `SECURITY.md` (bestaand beveiligingsmodel),
`IMPLEMENTATION_CHECKLIST.md` (waar elke verplichte test wordt gebouwd).

De kern van het nieuwe risico: tot nu toe praatte MSO vooral met diensten op het eigen netwerk die de eigenaar zelf
koos. De engine laat MSO **zelfstandig met vreemde servers op internet praten**, hun antwoorden ontleden en
**definities van buiten** inlezen. Alles wat van een indexer of een catalogus komt, is onvertrouwd.

## 1. Gegevensstromen

```
        Eigenaar (browser)                       Sonarr/Radarr (via MediaGuards inrichting)
              │ sessie + CSRF                              │ consumentsleutel
   ═══════════╪══════════════ G1 ═════════════════════════╪═══════════ G2 ═══════════
              ▼                                            ▼
        ┌───────────┐   /api/v1                     ┌───────────────┐  /newznab/api · /torznab/api
        │ web       │──────────────────────────────►│ api           │
        └───────────┘                               │  zoekdienst   │
                                                    │  orchestrator │
                             ┌──────────────────────┤  feeds        │
                             │                      └───────┬───────┘
                             ▼                              │ taken
                     ┌───────────────┐              ┌───────▼───────┐
                     │ PostgreSQL    │◄─────────────│ worker        │ gezondheid, scores, ontdekking,
                     │ + kluis (G5)  │              │               │ definitie-updates, migratie
                     └───────────────┘              └───────┬───────┘
                                                            │
                                    ┌───────────────────────▼────────────────────────┐
                                    │ ophaallaag (enige uitgang naar indexers)       │
                                    │ adrescontrole · vastpinnen · grenzen · redactie│
                                    └───────┬───────────────────────┬────────────────┘
   ═════════════════════════════ G3 ════════╪═══════════════════════╪══════ G4 ════════════
                                            ▼                       ▼
                               indexers op internet        cataloguskanaal (definities,
                               (Newznab, Torznab, RSS,      overzicht met SHA-256)
                               JSON, XML, HTML)
   ═════════════════════════════ G6 ═══════════════════════════════════════════════════
        LAN-diensten: SABnzbd · qBittorrent · MediaGuard · Prowlarr (optioneel) · eigen Spotweb (K7)
```

## 2. Vertrouwensgrenzen

| Grens | Tussen | Wat er overheen gaat | Vertrouwen |
|---|---|---|---|
| **G1** | browser ↔ web/api | beheerhandelingen, geheimen bij invoer | aangemeld + rol + CSRF |
| **G2** | Sonarr/Radarr ↔ feeds | zoekvragen, downloads | consumentsleutel, limiet per consument |
| **G3** | ophaallaag ↔ indexers op internet | zoekvragen, antwoorden, NZB/.torrent | **geen**: alles onvertrouwd |
| **G4** | ophaallaag ↔ cataloguskanaal | definities, overzicht | alleen na controle van SHA-256 en schema |
| **G5** | processen ↔ kluis/database | geheimen, instellingen, metingen | alleen de eigen processen |
| **G6** | MSO ↔ LAN-diensten | bestaande koppelingen | door de beheerder ingevoerd; bestaande regels |

## 3. Te beschermen zaken

| # | Zaak | Waarom |
|---|---|---|
| A1 | Geheimen: API-sleutels, cookies en passkeys van indexers; consumentsleutels; sleutels van LAN-diensten; de kluissleutel | toegang tot accounts van de eigenaar; een passkey identificeert de eigenaar bij een tracker |
| A2 | Het eigen netwerk en de diensten erop | MSO staat op het LAN en mag daar adressen bereiken |
| A3 | Integriteit van de inrichting: welke indexers actief zijn, limieten, modus, scores | bepaalt wat er gedownload wordt |
| A4 | Wat naar de downloadclients gaat | een kwaadaardig bestand komt op de opslag |
| A5 | Beschikbaarheid van MSO (en daarmee van zoeken in Sonarr/Radarr) | één samengevoegde indexer per protocol (ADR) |
| A6 | Kijk- en zoekgedrag: zoektermen, wat gewild is | privacy; gaat naar vreemde servers |
| A7 | Accounts en quota bij indexers | blokkade door te veel verzoeken treft de eigenaar |
| A8 | Auditlogboek en terugdraaibaarheid | bewijs en herstel |
| A9 | MediaGuard, Emby, kijkgeschiedenis, voortgang | harde eis van het platform: blijven altijd werken |

## 4. De negentien punten

Per punt: scenario → maatregelen → verplichte tests → restrisico. "Bestaand" verwijst naar code die er al is;
"nieuw" naar wat de engine toevoegt. Testnamen met `test_ie_sec_` zijn nieuw en verplicht; ze draaien met de
kwaadaardige simulator (`apps/mocks`, spoor S8) en vaste vectoren in `tests/vectoren/`.

### 4.1 SSRF

**Scenario's.** (a) Een definitie of catalogusregel noemt een adres op het eigen netwerk, of het beheeradres van
een andere dienst. (b) Een antwoord van een indexer bevat een downloadlink naar een intern adres. (c) Een beheerder
met de rol operator probeert via een testroute een intern adres af te tasten.

**Maatregelen.** Bestaand: `security.check_url` (alleen http/https, geen inloggegevens in het adres, blokkade van
link-local, metagegevensadressen, multicast en onbepaalde adressen; loopback standaard uit); adhoc-test alleen voor
een beheerder. Nieuw: **beleid per bron** — indexers uit de catalogus mogen alleen naar publieke adressen (ook
privébereiken, gedeelde adresruimte en unieke lokale IPv6-adressen geweigerd); LAN alleen voor klasse K7, ingevoerd
door een beheerder. Elke link uit een antwoord (download, paginering, spiegel) gaat opnieuw door dezelfde controle.
Een definitie mag alleen naar haar eigen gedeclareerde hosts. Poorten beperkt tot een vaste lijst voor
catalogusbronnen.

**Verplichte tests.** `test_ie_sec_ssrf.py`: catalogusbron naar privé-, loopback-, link-local- en
metagegevensadres (IPv4, IPv6, IPv4-in-IPv6, decimale en octale schrijfwijze) → `blocked_by_policy`, geen
verbinding; downloadlink naar intern adres → geweigerd; K7 naar LAN → toegestaan, alleen door beheerder. Bestaand:
`test_ssrf_guard`, `test_ssrf_on_connector_save`, `test_loopback_blocked_unless_allowed`.

**Restrisico.** K7 staat LAN bewust toe; een beheerder kan MSO dus naar een interne dienst laten vragen. Beperkt
doordat het een beheerdershandeling met auditregel is en het antwoord als indexerantwoord wordt ontleed.

### 4.2 DNS-rebinding

**Scenario.** Een naam wijst bij de controle naar een publiek adres en bij de verbinding naar een intern adres.
Vastgesteld in de huidige code: `check_url` lost de naam op, waarna de HTTP-client de naam opnieuw oplost.

**Maatregelen.** Nieuw: de ophaallaag lost één keer op, controleert **alle** teruggegeven adressen en verbindt met
het gecontroleerde adres (vastgepind), met de oorspronkelijke naam voor TLS-controle en de `Host`-kop. Bij elke
nieuwe verbinding opnieuw. Geen hergebruik van een verbinding over een naamswissel heen.

**Verplichte tests.** `test_ie_sec_rebinding.py`: naamserver in de test geeft eerst publiek, dan intern → de
verbinding gaat naar het eerste, gecontroleerde adres of wordt geweigerd; naam met gemengde antwoorden (één intern)
→ geweigerd.

**Restrisico.** De bestaande client voor LAN-diensten (`http_client`) houdt het oude gedrag; daar is het doel al een
LAN-adres dat de beheerder koos.

### 4.3 Onveilige doorverwijzingen

**Scenario's.** Een indexer verwijst door naar een intern adres, van https naar http, in een eindeloze keten, of
naar een andere host waar de sleutel dan in het adres meereist.

**Maatregelen.** Bestaand: doorverwijzingen worden standaard niet gevolgd. Nieuw: alleen waar een adapter het
declareert (downloadresolutie), hooguit 3 stappen, elk doel door de volledige adrescontrole, nooit naar een lager
schema, geheimen (sleutel in de query, koppen, cookies) worden **niet** meegegeven naar een andere host; een magnet
als doel is toegestaan en wordt als gegeven behandeld, niet gevolgd.

**Verplichte tests.** `test_ie_sec_redirects.py`: keten van 4 → afgebroken; doel intern → geweigerd; https→http →
geweigerd; andere host → verzoek zonder sleutel; kring → afgebroken.

**Restrisico.** Een indexer kan binnen zijn eigen host naar ongewenste inhoud verwijzen; dat valt onder 4.7.

### 4.4 XXE

**Scenario.** Een Newznab-/Torznab-antwoord, RSS-feed, NZB of XML-bron bevat een externe entiteit of DTD die een
lokaal bestand of intern adres inleest.

**Maatregelen.** Bestaand: `defusedxml` in `newznab_client.parse_xml` en bij NZB. Nieuw: **één** XML-ingang in de
ophaallaag voor alle adapters; DTD's, externe entiteiten en XInclude geweigerd; een adapter mag geen eigen
XML-parser aanroepen (afgedwongen met een lintregel of test op imports).

**Verplichte tests.** `test_ie_sec_xml.py`: externe entiteit naar bestand en naar adres, parameterentiteit, DTD van
buiten → `parse_error`, geen bestandstoegang, geen uitgaand verzoek; controle dat geen adapter een andere XML-parser
importeert.

**Restrisico.** Laag, zolang de ene ingang wordt gehandhaafd.

### 4.5 XML- en decompressiebommen

**Scenario's.** Geneste entiteiten ("miljard keer lachen"), een klein gecomprimeerd antwoord dat tot gigabytes
uitpakt, een antwoord zonder einde, of extreem diepe nesting in XML, JSON, HTML of YAML.

**Maatregelen.** Bestaand: `defusedxml` weigert entiteitsexpansie. Vastgesteld gat: `newznab_client._get` leest het
hele antwoord in het geheugen. Nieuw: gestreamd lezen met een harde grens **na** decompressie (zoekantwoord 8 MiB,
NZB 16 MiB, .torrent 10 MiB), alleen `gzip`/`deflate`, grens op nestdiepte en aantal knopen bij XML/JSON/HTML/YAML,
grens op aantal resultaten per antwoord, totale tijdgrens per verzoek.

**Verplichte tests.** `test_ie_sec_bombs.py`: entiteitenbom, gzip-bom (klein → groot), oneindige stroom, diepe
nesting in elk formaat → `too_large` of `parse_error` binnen de tijdgrens; piekgeheugen van het proces blijft onder
een vaste grens.

**Restrisico.** Veel middelgrote antwoorden tegelijk kunnen samen toch druk geven; zie 4.11.

### 4.6 Kwaadaardige Cardigann- en externe definities

**Scenario's.** Een definitie probeert code uit te voeren (sjabloon met functies, objecttags in YAML), haalt
gegevens bij een andere host op of stuurt de sleutel daarheen, bevat een reguliere uitdrukking die de verwerking
laat vastlopen, laat de interpreter eindeloos lussen, of geeft zich uit voor een bekende indexer om inloggegevens te
vangen.

**Maatregelen.** Nieuw (architectuur §4.3 en §9): definities zijn **alleen data**; YAML uitsluitend met de veilige
lader (geen objecttags, grens op ankers/aliassen); validatie tegen een eigen schema waarin een onbekend veld een
weigering is; plaatshouders worden ingevuld door vervanging uit een vaste lijst, **geen sjabloonmotor**; filters
alleen uit een vaste lijst van zuivere functies; reguliere uitdrukkingen begrensd in lengte en vorm en uitgevoerd
met een tijdgrens; interpretatie met een budget (stappen, tijd, invoer, uitvoer); uitgaande verzoeken alleen naar de
gedeclareerde hosts; geheimen alleen naar de host waarvoor ze zijn ingevoerd; herkomst en SHA-256 verplicht;
gefaseerde uitrol en quarantaine.

**Verplichte tests.** `test_ie_definitions_hostile.py` en `test_ie_sec_definitions.py`: YAML met objecttag, met
aliasbom, sjabloon met onbekende functie, verzoek naar vreemde host, catastrofale reguliere uitdrukking, lus, te
veel velden, challenge-stap → elk geweigerd of afgebroken met de juiste reden, zonder uitvoering en binnen de
tijdgrens; een eigenschappentest met willekeurige definities: de interpreter eindigt altijd binnen het budget en
doet nooit een verzoek buiten de gedeclareerde hosts.

**Restrisico.** Een geldige definitie binnen de subset kan nog steeds **verkeerde gegevens** leveren (verzonnen
resultaten, misleidende titels). Dat wordt opgevangen door scoring, nep-releasecontrole en quarantaine, niet door de
parser.

### 4.7 Malafide bestanden

**Scenario's.** Een indexer levert een .torrent of NZB met uitvoerbare inhoud, een bestand dat iets anders is dan
aangekondigd, een pad dat buiten de map treedt, een beschadigd bestand dat de parser of de downloadclient laat
vastlopen, of een magnet naar een bekende nep-release.

**Maatregelen.** Bestaand: `domain/releasegate.check_download` vóór elke eigen verzending (bestandenlijst van
.torrent, namen uit NZB-subjects, onleesbaar → geweigerd), weigerreden zonder parserdetails, blacklist met TTL,
opruiming van verdachte torrents alleen na goedkeuring. Nieuw: dezelfde controle op **elke** downloadresolutie van
de engine, ook bij levering via de feed aan Sonarr/Radarr; controle van het inhoudstype en van de eerste bytes;
groottegrenzen; padnamen met `..` of een absoluut pad → geweigerd; herhaalde nep-releases tellen in dimensie 7 en
leiden tot quarantaine van de bron. MSO pakt zelf nooit iets uit en voert nooit iets uit.

**Verplichte tests.** `test_ie_sec_payloads.py`: .torrent met uitvoerbaar bestand, met padtraversal, beschadigd;
NZB met uitvoerbare namen; HTML in plaats van NZB; te groot → geweigerd met audit; via de feed krijgt de afnemer een
nette fout, geen bestand. Bestaand: `test_torrent_payload_v1_v2_hybrid_and_unreadable`,
`test_recovery_send_magnet_and_unreadable_torrent`.

**Restrisico.** Bij een magnet is de inhoud vooraf niet te zien; de controle ná het downloaden (bestaande
torrentdiagnose) blijft nodig. Kwaadaardige inhoud in een gewoon mediabestand ziet MSO niet.

### 4.8 Lekken van inloggegevens en API-sleutels

**Scenario's.** Een sleutel staat in een adres dat naar de afnemer gaat, in een foutmelding, in een doorverwijzing
naar een andere host, in een back-up, in het auditlogboek, of wordt door een definitie naar een andere host
gestuurd. Een cookie van de gebruiker voor indexer A wordt naar indexer B gestuurd.

**Maatregelen.** Bestaand: kluis met AES-256-GCM en de naam als associated data; de API geeft nooit een geheim
terug; back-ups standaard zonder geheimen; `release_cache` bewaart het downloadadres zonder geheime parameters en
zet ze bij het ophalen terug; MSO neemt geen geheimen van MediaGuard over. Nieuw: geheimen zijn **gebonden aan een
host** (de ophaallaag voegt ze alleen toe voor de host van de indexer); cookies per indexer gescheiden; bij de
migratie neemt MSO geen geheimen uit Prowlarr over; de consumentsleutel is het enige geheim dat de forks kennen;
MSO ontvangt nooit sleutels van de forks (ADR, besluit 2).

**Verplichte tests.** `test_ie_sec_secrets.py`: geen geheim in enig API-antwoord, feedantwoord, `SourceReport`,
auditregel of taakfout; geheim niet naar een andere host; cookie van A nooit in een verzoek naar B; back-up zonder
geheimen bevat geen indexersleutel of cookie. Bestaand: `test_vault_encrypts_and_never_exposes`.

**Restrisico.** Wie de opslag van de app kan lezen (kluissleutel en database), heeft alle geheimen; dat is de
bestaande grens van de installatie.

### 4.9 Logredactie

**Scenario.** Nieuwe geheimvormen komen in een logregel: passkey in een torrentadres, cookiewaarde, sleutel in een
pad in plaats van een query, sleutel in een stuk antwoord dat in een foutmelding wordt geciteerd.

**Maatregelen.** Bestaand: `RedactingFilter` op elke regel, patronen voor `apikey`, `passkey`, `token`, `cookie`,
inloggegevens in adressen en eigen sleutelvormen; taakfouten en `last_error` geredigeerd. Nieuw: adressen worden in
logs en fouten tot **schema + host** teruggebracht (bestaand `safe_host`) in plaats van te vertrouwen op patronen;
antwoorddelen worden nooit in een fout geciteerd; de geheimen van een bron worden als letterlijke waarden aan de
redactie toegevoegd zolang een verzoek loopt; patronen aangevuld voor passkeys in paden en voor `rsskey`/`authkey`/
`torrent_pass`-achtige namen.

**Verplichte tests.** `test_ie_redaction.py`: elk nieuw geheimtype in query, pad, kop, cookie en antwoord → komt in
geen logregel, taakfout, auditregel of UI-veld voor (de test zoekt de letterlijke waarde in alle uitvoer).
Bestaand: `test_redaction_in_logs`, `test_last_error_is_redacted`. De CI-logcontrole van de stackproef
(`test_smoke_logcheck.py`) krijgt de nieuwe waarden erbij.

**Restrisico.** Een geheim in een vorm die geen patroon en geen bekende waarde raakt (bijv. gedeeltelijk
afgekapt). Beperkt door adressen niet te loggen.

### 4.10 Toeleveringsketen

**Scenario's.** Een gemanipuleerde catalogus of definitie-update; een overgenomen cataloguskanaal; een nieuwe
afhankelijkheid (YAML, HTML-selectoren) met een kwetsbaarheid of kwaadaardige versie; een basisimage zonder vaste
digest.

**Maatregelen.** Bestaand: afhankelijkheden op exacte versie; `scripts/check_dockerfile_digests.py`; acties in de
workflows op commit vastgepind; herkomstcontrole van kopieën (`scripts/bronkopie.py`). Nieuw: definities met
SHA-256 tegen een overzicht dat zelf via het vertrouwde kanaal wordt gecontroleerd; een afwijking weigert de hele
ronde; gefaseerde uitrol, kanarie en automatische terugval; nieuwe afhankelijkheden zuiver Python, met hash
vastgepind, zo weinig mogelijk; geen pakket met eigen C-parser voor onvertrouwde HTML; herkomst- en licentieregel
per definitie (pariteit §5.3).

**Verplichte tests.** `test_ie_updates_integrity.py`: gewijzigd bestand, gewijzigd overzicht, ontbrekende regel,
teruggezette (oudere) versie → ronde geweigerd, vorige versie blijft actief; `test_ie_definitions_provenance.py`;
bestaande `test_dockerfile_digests.py`.

**Restrisico.** Wordt het vertrouwde kanaal zelf overgenomen mét de controlewaarde, dan helpt alleen de subset (er
kan nog steeds geen code worden uitgevoerd) en de kanariefase. Een ondertekening met een sleutel buiten het kanaal
is een latere versterking (open punt T-1).

### 4.11 Uitputting van middelen

**Scenario's.** Trage indexers houden alle draden bezet; veel grote antwoorden vullen het geheugen; een afnemer of
een aangemelde gebruiker stuurt een stortvloed zoekvragen; 500 gezondheidscontroles starten tegelijk; de database
groeit door metingen; een definitie verbruikt de processor.

**Maatregelen.** Bestaand: tijdbudget per zoekactie, grens per gebruiker (`search.max_concurrent_per_user`), limiet
en dagquotum per consument, API-limiet per sessie, bewaartermijnen met uurcompressie, middelenlimieten van de
containers. Nieuw: globale en per-host gelijktijdigheidsgrens, adaptief; selectie van bronnen per zoekvraag zodat
het werk niet meegroeit met het aantal indexers; grenzen op antwoordgrootte en verwerkingstijd; gespreide
achtergrondtaken; een wachtrij met een maximum (vol → `backoff`, geen ophoping); budget per definitie.

**Verplichte tests.** `test_ie_sec_exhaustion.py`: N trage bronnen → zoekvraag eindigt binnen het tijdbudget met
status per bron; stortvloed via de feed → 429 volgens de limiet, de UI blijft antwoorden; prestatieproef op
10/50/100/250/500 (architectuur §15.3) met een grens op piekgeheugen.

**Restrisico.** Binnen de limieten kan een afnemer het quotum van de bronnen opmaken (zie 4.18). Eén proces per
rol: een vastgelopen worker raakt de taken, niet de API.

### 4.12 SQL-injectie

**Scenario.** Titels, categorienamen, velden uit definities of zoektermen komen ongecontroleerd in een query;
sorteer- of filtervelden uit de API worden als kolomnaam gebruikt.

**Maatregelen.** Bestaand: overal geparametriseerde queries (psycopg), slugs met een vast patroon, invoermodellen
met pydantic. Nieuw, als bouwregel: geen samengestelde SQL uit invoer; sorteer- en filtervelden via een vaste
toewijzing naar kolommen; JSON-velden via parameters.

**Verplichte tests.** `test_ie_sec_sqli.py`: bekende aanvalsreeksen in titel, categorie, definitieveld, zoekterm,
sorteerveld en slug → gewoon als tekst opgeslagen of geweigerd, tabellen ongemoeid; een statische controle op
samengestelde SQL in de nieuwe mappen.

**Restrisico.** Laag.

### 4.13 XSS

**Scenario.** Een titel, omschrijving, groepsnaam, categorienaam of foutmelding van een indexer, of een veld uit een
definitie, bevat opmaak of script en wordt in de UI getoond; een link uit een antwoord gebruikt een uitvoerbaar
schema.

**Maatregelen.** Bestaand: de UI (React) ontsnapt tekst standaard; beveiligingskoppen (`nosniff`, kaderverbod);
foutantwoorden zonder interne details. Nieuw, als bouwregel: geen ruwe HTML-weergave van gegevens van buiten; links
uit antwoorden alleen als tekst of met een toegestane schemalijst (http, https, magnet) en nooit rechtstreeks
aanklikbaar naar de bovenstroomse bron met geheim; een inhoudsbeleid (CSP) voor de UI als versterking; de feeds
leveren XML met correcte ontsnapping (bestaand `xmlout.py`).

**Verplichte tests.** `test_ie_sec_xss` (web-unittest en Playwright tegen de teststack): resultaten en definities
met script, gebeurtenisattributen en een uitvoerbaar linkschema → als tekst zichtbaar, geen uitvoering; feed met
dezelfde invoer blijft geldige XML.

**Restrisico.** Een afnemer van de feed (Sonarr/Radarr) toont de titel in zijn eigen UI; dat valt buiten MSO.

### 4.14 CSRF

**Scenario.** Een pagina van buiten laat de browser van een aangemelde beheerder een indexer toevoegen, een sleutel
vervangen of een migratiestap starten.

**Maatregelen.** Bestaand: cookie `SameSite=Strict` en `HttpOnly`, verplicht `X-CSRF-Token` op elke muterende
aanvraag met sessie, CORS standaard uit. Nieuw: geen uitzonderingen; alle nieuwe muterende routes vallen onder
dezelfde controle; de feeds zijn alleen-lezen plus downloaden en werken met een sleutel, niet met de sessie; geen
muterende handeling via GET.

**Verplichte tests.** Per nieuw routebestand een test dat elke muterende route zonder token 403 geeft (uitbreiding
van `test_csrf_required_for_mutations`), en een test dat geen nieuwe GET-route iets wijzigt.

**Restrisico.** Laag.

### 4.15 Ongeautoriseerde wijzigingen van de inrichting

**Scenario's.** Een operator of kijker activeert een indexer, haalt iets uit quarantaine of start de migratie; de
automatisering wijzigt iets wat de eigenaar had teruggezet; een machine-sleutel met leesrecht wijzigt iets; een
definitie-update verandert stil het gedrag van een actieve indexer.

**Maatregelen.** Bestaand: rollen viewer < operator < admin, machine-sleutels met vaste scope, standaard
alleen-lezen, risicoklassen, "eigen keuze" (`change_overrides`), auditregel bij elke wijziging. Nieuw: toevoegen,
wijzigen, geheimen, uit quarantaine halen, catalogus toevoegen en migratie alleen voor een beheerder; testen voor
een operator; automatische handelingen alleen uit de tabel in architectuur §12 en alleen in de bijbehorende modus;
een nieuwe versie van een definitie doorloopt de kanariefase en staat in "Wat MSO deed".

**Verplichte tests.** Per route een rollentest (401 zonder aanmelding, 403 onder de vereiste rol);
`test_ie_sec_authz.py`: machine-sleutel `read` kan niets wijzigen; in alleen-lezen activeert de automatisering
niets; een door de eigenaar uitgezette bron wordt niet automatisch weer aangezet.

**Restrisico.** Een beheerder kan alles; dat is de bedoeling. Een gestolen beheerderssessie valt onder de bestaande
sessieregels.

### 4.16 Circulaire API-verzoeken

**Scenario's.** (a) Prowlarr heeft MSO als indexer en MSO gebruikt Prowlarr als bron (bestaand geval). (b) Na de
ADR: Sonarr/Radarr → MSO-feed → bron; de Recovery Engine vraagt MediaGuard om een herzoek → Sonarr/Radarr → MSO-feed
→ herstel start opnieuw. (c) Tijdens de overstap staan dezelfde bovenstroomse indexers zowel via Prowlarr als native
in de forks: elke zoekvraag raakt de bron twee keer. (d) Een indexer in de catalogus is zelf een andere MSO of een
andere verzamelaar die terugvraagt.

**Maatregelen.** Bestaand: `search/origin.py` met trace, hop-limiet, bron-graaf, herkenning van de aanroeper
(consumentsleutel, user-agent, lopende uitgaande vraag) en uitsluiting van MSO's eigen registratie; weigering
`cycle_detected`/`hop_limit`. Nieuw: een vraag die via de feed binnenkomt, gaat **nooit** naar Prowlarr, MediaGuard
of de forks en start **nooit** een herstel- of herzoekactie; het herzoek van de Recovery Engine heeft eigen
idempotentie per item en tijdvenster (bestaand) en de feedvraag die eruit volgt, wordt als gewone vraag behandeld;
dubbele paden tijdens de overstap worden door de Migration Assistant gemeten en getoond (stap 10) en de planner
ontdubbelt op bovenstroomse host; native adapters zijn bladknopen en sturen de kringkop niet naar vreemde bronnen.

**Verplichte tests.** `test_ie_sec_cycles.py`: de vier scenario's met de simulatoren; telling van uitgaande
verzoeken per bovenstroomse bron per zoekvraag = hooguit 1; herzoek → feedvraag → geen tweede herzoek. Bestaand:
`test_search_origin.py` (zonder bewaking 7 geneste vragen, met bewaking 1), `test_mediaguard_sync_cycle.py`.

**Restrisico.** Een vreemde verzamelaar die de kringkop niet doorgeeft en via een omweg terugvraagt; begrensd door
de limiet per consument en het herkennen van een lopende identieke vraag.

### 4.17 Onbeperkte herhalingen

**Scenario's.** Een bron die altijd faalt wordt eindeloos opnieuw geprobeerd; een fout in een taak veroorzaakt een
lus; een verlopen sleutel leidt tot duizenden aanmeldpogingen en een blokkade van het account; herhalingen op
meerdere lagen vermenigvuldigen elkaar.

**Maatregelen.** Bestaand: taken met een maximum aantal pogingen en exponentiële backoff met spreiding; afkoeling
en noodrem van de automatisering; backoff per directe indexer. Nieuw: **herhalen gebeurt op precies één laag** (de
orchestrator); adapters herhalen nooit; binnen een zoekactie hooguit één herhaling, alleen bij een verbindingsfout
vóór de eerste byte; stroomonderbreker per bron; `auth_error`, `quota_exhausted` en `challenge_required` worden
**niet** herhaald maar worden een inbox-item; `Retry-After` wordt gevolgd; elke lus heeft een harde bovengrens.

**Verplichte tests.** `test_ie_breaker.py` en `test_ie_sec_retries.py`: altijd falende bron → aantal verzoeken in
een uur onder een vaste grens; `auth_error` → precies één poging en één inbox-item; herhaling telt niet dubbel over
lagen (telling bij de simulator).

**Restrisico.** Laag.

### 4.18 Misbruik van externe API's

**Scenario's.** MSO overschrijdt de limieten of voorwaarden van een indexer en de eigenaar wordt geblokkeerd; de
schaduwmeting of ontdekking belast gratis diensten onnodig; MSO wordt gebruikt om via de feed andermans quotum op
te maken; MSO probeert een afscherming te passeren.

**Maatregelen.** Bestaand: limiet per minuut en dagquotum per bron, limiet per consument, herkenbare user-agent.
Nieuw: limieten uit de definitie en uit antwoordkoppen als bovengrens; proefverkeer begrensd (architectuur §6.4);
ontdekking alleen binnen catalogi, geen crawlen; toegangsklasse K8 voor alles wat een challenge vraagt of
geautomatiseerd gebruik verbiedt; **geen** CAPTCHA-oplossing, geen omzeiling van toegangscontrole, geen registratie
van accounts, geen wisselende identiteit om limieten te ontlopen; bij `challenge_required` stopt MSO en meldt het.

**Verplichte tests.** `test_ie_ratelimit.py`: nooit meer verzoeken dan de limiet, ook met gelijktijdige
zoekvragen; `test_ie_sec_policy.py`: K8 is niet te activeren, ook niet via de API; een definitie met een
challenge-stap wordt geweigerd; proefverkeer blijft onder zijn grens.

**Restrisico.** Voorwaarden van indexers veranderen; de classificatie kan achterlopen. De toegangsklasse wordt bij
elke catalogusupdate opnieuw beoordeeld en de eigenaar blijft verantwoordelijk voor zijn accounts.

### 4.19 Bestaand beleid: kluis, noodstop, audit, terugdraaien

De engine mag het bestaande beleid nergens verzwakken. Vastgelegd als eisen:

| Beleid | Bestaand | Eis aan de engine |
|---|---|---|
| **Kluis** | `vault.py`; API geeft alleen `ingesteld`/`leeg`; back-up standaard zonder geheimen | elk nieuw geheim in de kluis onder `indexer.<slug>.<veld>`; geen geheim in tabellen, definities of instellingen |
| **Alleen-lezen als standaard** | er wordt niets extern geschreven | de engine schrijft in alleen-lezen niets extern en activeert niets; lezen, testen en voorstellen mag |
| **Noodrem en pauze** | `autopilot_hold`, pauzeknop | stopt alle automatische handelingen van de engine (activeren, uitzetten, definities activeren, migratiestappen); controles lopen door |
| **Noodstop van MediaGuard** | bij noodstop geen zoekaanvragen aan MediaGuard | blijft; de engine voegt geen route toe die dat omzeilt |
| **Audit** | `audit_log` wordt nooit opgeruimd; details opgeschoond | elke overgang in de levenscyclus, elke definitiewissel, elke migratiestap en elk geheim dat gezet of gewist wordt is een auditregel |
| **Terugdraaien** | wijzigingssets met driftcontrole; nooit onbeheerd verwijderen | de engine verwijdert nooit zelf een indexer (alleen uitzetten); extern schrijven alleen via wijzigingssets; definities hebben eigen terugval |
| **Vergrendelde grenzen** | o.a. nooit bestanden verwijderen, nooit automatisch opzeggen, MediaGuards kwaliteitseisen leidend | ongewijzigd; verplichtingen van K6 komen erbij als grens |
| **MediaGuard** | `ALLOWED_WRITES` vast; client weigert andere schrijfacties | ongewijzigd; geen nieuwe schrijfroute |
| **Harde eis van het platform** | kijkgeschiedenis, voortgang en Emby blijven werken | de engine raakt ze niet: geen toegang tot mediabestanden, Emby of de MediaGuard-database |

**Verplichte tests.** `test_ie_sec_policy.py`: in alleen-lezen geen externe schrijfactie en geen activering; met
noodrem geen automatische handeling; verwijderen alleen door een beheerder; elke overgang heeft een auditregel;
`test_compat_matrix_lists_the_optional_read_routes` en `test_locked_integrity_settings_cannot_change` blijven groen.

**Restrisico.** Geen nieuw risico, mits de tests de eisen blijven afdwingen.

## 5. Overzicht verplichte tests

| Punt | Testbestand (nieuw) | Spoor |
|---|---|---|
| 1 SSRF | `test_ie_sec_ssrf.py` | S1 |
| 2 DNS-rebinding | `test_ie_sec_rebinding.py` | S1 |
| 3 Doorverwijzingen | `test_ie_sec_redirects.py` | S1 |
| 4 XXE | `test_ie_sec_xml.py` | S1 |
| 5 Bommen | `test_ie_sec_bombs.py` | S1 |
| 6 Definities | `test_ie_sec_definitions.py`, `test_ie_definitions_hostile.py` | S3 |
| 7 Bestanden | `test_ie_sec_payloads.py` | S2 |
| 8 Geheimen | `test_ie_sec_secrets.py` | S1 |
| 9 Redactie | `test_ie_redaction.py` | S1 |
| 10 Toeleveringsketen | `test_ie_updates_integrity.py`, `test_ie_definitions_provenance.py` | S3 |
| 11 Uitputting | `test_ie_sec_exhaustion.py` + prestatieproef | S6, S8 |
| 12 SQL-injectie | `test_ie_sec_sqli.py` | S8 |
| 13 XSS | `test_ie_sec_xss` (web + Playwright) | golf 2 (UI) |
| 14 CSRF | per routebestand | elk spoor met routes |
| 15 Autorisatie | `test_ie_sec_authz.py` + per route | elk spoor met routes |
| 16 Kringen | `test_ie_sec_cycles.py` | S6 |
| 17 Herhalingen | `test_ie_sec_retries.py`, `test_ie_breaker.py` | S1, S6 |
| 18 Misbruik | `test_ie_sec_policy.py`, `test_ie_ratelimit.py` | S1, S4 |
| 19 Beleid | `test_ie_sec_policy.py` | S4, golf 2 |

Een onderdeel uit de checklist kan niet worden afgevinkt zolang de bijbehorende test uit deze tabel ontbreekt of
rood is.

## 6. NIET GEVALIDEERD

- Dit is een ontwerp op papier. Geen enkele maatregel onder "nieuw" bestaat; geen enkele test onder "verplicht" is
  geschreven of gedraaid.
- De bestaande maatregelen zijn vastgesteld door de code en `SECURITY.md` te lezen, niet door de tests te draaien.
- De twee vastgestelde gaten (adres niet vastgepind na controle; antwoord onbegrensd in het geheugen) zijn uit de
  code afgeleid en niet met een proef aangetoond.
- Er is geen penetratietest gedaan en geen controle tegen echte indexers, een echte NAS of echte accounts.
- Het gedrag van Sonarr/Radarr als afnemer van de feed (XSS in hun UI, hun eigen herhalingen) valt buiten dit model.

**Open punten**

| # | Punt | Aanbeveling |
|---|---|---|
| T-1 | Ondertekening van het catalogusoverzicht met een sleutel buiten het kanaal | later toevoegen; nu SHA-256 via het vertrouwde kanaal plus de subset |
| T-2 | Inhoudsbeleid (CSP) voor de UI | meenemen in de UI-golf; eerst in meldstand |
| T-3 | Ook de bestaande LAN-client het adres laten vastpinnen | apart beoordelen; raakt de koppelingsbewaking |
