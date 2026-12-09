# Autonome indexer-ontdekking en automatisch indexerbeheer

**Status: Bezig.** Dit document beschrijft wat er op de branch `feat/prowlarr-vervanging` gebouwd is, niet wat het
ontwerp ooit beoogde. Het ontwerp staat in `INDEXER_ENGINE_ARCHITECTURE.md` §5 en §12. Alles is alleen tegen
simulatoren (mocks) en lokale testgegevens beproefd; zie "NIET GEVALIDEERD" onderaan.

## 1. Wat het doet

MSO kan indexers uit een **vertrouwde catalogus** zelf beoordelen, beproeven, activeren en onderhouden. Er is **geen
vrije ontdekking op internet**: MSO zoekt niet met een zoekmachine en crawlt niets. Het werkt uitsluitend met
catalogusregels die een herkomst en een toegangsklasse hebben.

| Onderdeel | Code | Taak |
|---|---|---|
| Catalogus en classificatie | `apps/core/mso/features/discovery/{catalog,classify}.py` | catalogus laden, SHA-256 en schema controleren, klasse K1–K8 vaststellen |
| Werkstroom en levenscyclus | `apps/core/mso/features/discovery/workflow.py` | geschiktheid, dubbelingen, proef, promotie, quarantaine, uitzetten |
| Vragen aan de eigenaar | `apps/core/mso/features/discovery/inbox.py` | items voor "Wacht op jou" (account, sleutel, akkoord, challenge) |
| Indexeronderhoud | `apps/core/mso/features/indexer_autopilot/` | ontzien, uitschakelen, hertesten, heractiveren, prioriteit, terugdraaien |
| Scores | `apps/core/mso/features/scoring/` | 17 dimensies, proefperiode, uitleg per bron |
| Migraties | `0720_discovery.sql`, `0760_indexer_autopilot.sql` | alleen toevoegend |

## 2. Toegangsklassen

Elke catalogusregel heeft precies één klasse; bij twijfel de strengste.

| Klasse | Naam | Wat MSO zelf mag |
|---|---|---|
| K1 | Open | toevoegen, beproeven, activeren, weer uitzetten |
| K2 | Gratis account | voorstellen; wacht op de sleutel van de eigenaar |
| K3 | Gratis met limiet | als K2; plant binnen het quotum |
| K4 | Betaald | alleen adviseren; nooit afsluiten, betalen of opzeggen |
| K5 | Op uitnodiging | alleen tonen |
| K6 | Privé met verplichting | alleen na keuze van de eigenaar |
| K7 | Eigen beheer | alleen op een door de beheerder ingevoerd adres |
| K8 | Geblokkeerd | niets; niet te activeren, ook niet door goedkeuring in de inbox |

MSO maakt nooit een account aan, lost geen challenge of CAPTCHA op, aanvaardt geen voorwaarden namens de eigenaar en
betaalt niets.

## 3. Levenscyclus

`ontdekt → wacht_op_jou → proef → actief → (quarantaine | uit)`. Elke overgang is een auditregel. Een bron wordt
uitgezet, nooit verwijderd; verwijderen kan alleen een beheerder.

## 4. Instellingen

| Sleutel | Standaard | Betekenis |
|---|---|---|
| `indexers.onboarding_preference` | zie `discovery/settings.py` | voorkeur voor het ontdekken (gratis zelf regelen, gratis eerst, alles zelf kiezen) |
| `discovery.enabled`, `discovery.interval_h` | zie `discovery/settings.py` | periodieke ontdekkingsronde (`discovery.run`, elk uur beoordeeld) |
| `discovery.trial_days`, `discovery.trial_min_ok`, `discovery.failures_before_disable` | zie `discovery/settings.py` | proefperiode en uitval |
| `indexer_autopilot.auto_manage_indexers` | uit | hoofdschakelaar "Laat MSO mijn indexers automatisch beheren" |
| `indexer_autopilot.auto_manage_free_indexers` | uit | goedgekeurde gratis bronnen na hun proef activeren |
| `indexer_autopilot.mode` | `advies` | `alleen_lezen`, `advies`, `automatisch_veilig`, `toestemming_nodig` |
| `indexer_autopilot.*` (overige drempels) | zie `indexer_autopilot/settings.py` | meetvenster, afkoeling, hertest, quotumbewaking, experimenten |

De modus die werkelijk geldt (`effective_mode`) is nooit ruimer dan de stand van MSO: in de alleen-lezen stand is
het altijd `alleen_lezen`; zonder hoofdschakelaar hooguit `advies`; bij een pauze of open noodrem voert het
onderhoud niets zelf uit.

## 5. Routes

| Route | Rol | Doel |
|---|---|---|
| `GET /api/v1/discovery/{classes,catalog,status,runs,inbox,costs}` | kijker | lezen |
| `POST /api/v1/discovery/run` | operator | ontdekkingsronde starten |
| `POST /api/v1/discovery/catalog/import` | beheerder | eigen catalogus aanleveren (met SHA-256) |
| `POST /api/v1/discovery/entries/{id}/{choose,secret,activate,disable,reactivate}` | beheerder | handeling op één regel |
| `GET /api/v1/indexer-autopilot/{status,actions,inbox}` | kijker | stand, beslissingen, "Wacht op jou" |
| `POST /api/v1/indexer-autopilot/settings` | beheerder | schakelaars, modus, drempels |
| `POST /api/v1/indexer-autopilot/run-cycle` | operator | cyclus; standaard een proefronde (`dry_run: true`) |
| `POST /api/v1/indexer-autopilot/actions/{id}/rollback` | beheerder | beslissing terugdraaien, met reden |
| `POST /api/v1/indexer-autopilot/inbox/{id}/decide` | beheerder | `approve`, `dismiss` of `snooze` |
| `POST /api/v1/indexer-autopilot/overrides/{slug}` | operator | indexer handmatig vergrendelen of ontgrendelen |

Deze routes staan bewust nog niet in de OpenAPI-export (`include_in_schema=False`); zie het open besluit in
`IMPLEMENTATION_CHECKLIST.md` §9. Machine-sleutels komen er niet binnen: de routes staan niet in de vaste leeslijst.

## 6. In de web-UI

- **Overzicht:** de hoofdschakelaar en tegels met indexercijfers uit `GET /api/v1/overview`
  (blok `indexer_engine`). Zonder meting staat er "Nog niet gemeten", nooit een ingevuld getal.
- **NZB-indexers / Torrent-indexers:** "Wacht op jou" (vragen van de ontdekking én toestemmingen van het onderhoud),
  catalogus met klasse, geconfigureerde indexers met vergrendeling, prestaties met uitleg, quarantaine, definities,
  zoekprofielen, kosten en de Prowlarr-overstap.
- **Setup:** één vinkje zet `auto_manage_indexers` en `auto_manage_free_indexers`. De modus blijft de standaard
  van de kern (`advies`); wie wil dat MSO zelf handelt, kiest daarna `automatisch_veilig` op het indexerscherm.

## 7. Grenzen van wat er nu is

- De eigen engine in de zoekdienst staat sinds golf 3A-plus **standaard aan** (`search.native_engine`). Ontdekte en
  geactiveerde indexers doen dus direct mee aan zoekvragen, feeds en herstel, zonder Prowlarr. Een beheerder kan de
  instelling uitzetten; dan loopt alles weer via de bestaande directe client.
- **De meegeleverde catalogus bevat alleen voorbeeldregels** (`discovery/bundled.py`, 9 regels). Het is eigen werk
  (clean-room) onder GPL-3.0-only, met per regel een herkomstregel en SHA-256: één voorbeeld per protocolsoort
  (Newznab, Torznab, Spotweb, RSS; klasse K1) en één per klasse K2 tot en met K6. De adressen zijn gereserveerde
  documentatienamen (`.example`) die niet bestaan. Een voorbeeldregel (`access.example`) wordt getoond met zijn
  klasse en uitleg, maar nooit beproefd, nooit voorgesteld en er gaat geen verzoek naar toe. Er staat geen K8-bron
  in, geen bron met een challenge of CAPTCHA, en niets is overgenomen uit Jackett, Prowlarr of Cardigann.
- **Een verse installatie ontdekt dus nog geen echte bron uit zichzelf.** Echte bronnen komen uit een catalogus die
  een beheerder aanlevert of uit een vertrouwd kanaal, elk met een eigen herkomstregel en verenigbare licentie
  (checklist L-1, S3-4). Met zo'n catalogus loopt het pad ontdekt → proef → actief → zoeken zonder Prowlarr; dat
  is beproefd tegen simulators (`test_prowlarr_replacement_e2e.py`, mock).
- Een RSS-regel uit een catalogus kan nog niet als indexer worden aangemaakt ("adapter rss is nog niet
  beschikbaar"); de adapter bestaat in de engine, de koppeling met de ontdekking nog niet.
- Een open indexer zonder sleutel wordt door de engine zonder sleutel bevraagd; een bron die toch een sleutel wil,
  meldt zelf de inlogfout en komt dan in "Wacht op jou".
- Het onderhoud beheert alleen eigen indexers (`direct:<slug>`). Bronnen die via Prowlarr lopen blijven buiten het
  automatisch beheer.
- De toestemmingsvraag van het onderhoud toont de technische naam van de indexer (de slug), niet het label.

## 8. Testbewijs

Unit- en databasetests in `apps/core/tests/unit/`: `test_indexer_discovery_{catalog,classify,workflow}.py`,
`test_indexer_autopilot_{db,engine,inbox,policy}.py`, `test_indexer_scoring_*.py`. Web:
`apps/web/tests/unit/indexerbeheer.test.tsx` met antwoorden in exact de vorm van de kern. De CI-runs en aantallen
staan in `TEST_RESULTS.md` (§0f). Alle bronnen in deze tests zijn simulatoren (**mock**).

## NIET GEVALIDEERD

- Geen echte indexer, tracker, catalogusaanbieder of account. Elke "bron" in de tests is een simulator.
- Geen echte TrueNAS-installatie; geen langdurige proefperiode met echt zoekverkeer.
- Of de drempels van het onderhoud (afkoeling, hertest, quotumbewaking) in de praktijk goed staan, is niet gemeten.
- De licenties van externe definitieverzamelingen zijn niet nagelezen (L-1); daarom is er geen meegeleverde bron.
