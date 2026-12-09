# MediaGuard en de eigen indexer-engine van MSO

**Status: Bezig.** Dit document beschrijft hoe MSO met zijn eigen indexer-engine naast MediaGuard werkt op de branch
`feat/prowlarr-vervanging`. De bestaande koppeling (leesroutes, herzoek, compatibiliteitsmatrix) staat ongewijzigd in
`INTEGRATION_MEDIAGUARD.md`. Het volledige besluit met alle afwegingen staat in `INDEXER_ENGINE_ARCHITECTURE.md` §10.
Alles is alleen tegen simulatoren (mocks) beproefd; zie "NIET GEVALIDEERD" onderaan.

## 1. ADR: strategie C

**Besluit.** Sonarr/Radarr bevragen MSO via de bestaande feeds `/newznab/api` en `/torznab/api`. MediaGuard zet die
twee indexers in Sonarr/Radarr met zijn bestaande inrichtingsstand `direct`. **Er zijn 0 wijzigingen in de broncode
van MediaGuard** voor dit traject.

| Strategie | Kern | Oordeel |
|---|---|---|
| A | nieuwe stand "mso" in MediaGuard, met eigen client en UI | afgewezen: grote wijziging in twee repos tegelijk |
| B | MSO bootst de Prowlarr-API na | afgewezen (schrijvend deel): MediaGuard zou de sleutels van Sonarr/Radarr naar MSO sturen en er ontstaan twee inrichters |
| **C** | MSO-feeds via MediaGuards stand `direct` | **gekozen**: beide kanten bestaan al, één inrichter, geen sleutelstroom naar MSO |
| D | B + C + native herkenning | alleen twee begrensde, optionele aanvullingen; niet gebouwd |

Bindende regels uit het besluit:

1. **Eén inrichter.** Alleen MediaGuard schrijft in Sonarr/Radarr. MSO krijgt geen API-sleutels van Sonarr/Radarr
   en bouwt geen app-synchronisatie.
2. **Eén sleutel per afnemer.** De beheerder maakt in MSO een consument aan en voert die sleutel zelf in
   MediaGuards inrichting in. MSO schrijft niet in MediaGuard; `ALLOWED_WRITES` in de MSO-client is ongewijzigd.
3. **Bereik.** De twee regels krijgen het bereik "beide"; MSO scheidt anime en normaal zelf op de gevraagde
   categorieën.
4. **Geen kring.** Een zoekvraag die via de feed binnenkomt, gaat nooit naar Prowlarr, MediaGuard of Sonarr/Radarr.
5. **MediaGuard beslist.** MSO levert kandidaten en uitleg; de keuze wat er gedownload wordt blijft bij MediaGuard
   en Sonarr/Radarr (`decision_owner: mediaguard`).

Geaccepteerd nadeel: Sonarr/Radarr zien per protocol één indexer. Valt MSO uit, dan valt die ene indexer uit.
Prioriteit, minimum seeders en uitsluiting per bron regelt MSO.

## 2. Wat er in MSO gebouwd is

| Onderdeel | Code | Wat het doet |
|---|---|---|
| Feeds | `apps/core/mso/features/newznab_server/` | `/newznab/api` en `/torznab/api` met consumentsleutels en limieten; met `search.native_engine` aan (standaard aan sinds golf 3A-plus) loopt de zoekvraag via de eigen engine |
| Zoekdienst | `apps/core/mso/features/search/`, `search_orchestrator/` | met `search.native_engine` aan: uitwaaieren over eigen indexers via de engine; Prowlarr blijft een bron zolang die aan staat |
| Herstelresultaat | `apps/core/mso/features/recovery/result.py` | `RecoveryResult`, zie §3 |
| Stand in het overzicht | `apps/core/mso/features/overview/api.py` | blok `indexer_engine.mediaguard_sync` |
| Preview voor MediaGuard | `apps/core/mso/features/prowlarr_migration/` (stap 9) | de twee regels voor de stand `direct`, om over te nemen |

## 3. `RecoveryResult`

Elk herstel (handmatig via `/api/v1/recovery` en het automatische terugvalpad) levert naast het bestaande antwoord
het veld `recovery_result`, contract `recovery-result/1`:

| Veld | Inhoud |
|---|---|
| `media_ref` | het item waar het om gaat |
| `status` | `found`, `fallback_used`, `exhausted` of `blocked` |
| `reason` | uitleg in gewone taal |
| `candidates` | hooguit 10 kandidaten: `release_key`, `protocol`, `source_id`, `size_bytes`, `seeders`, `age_days`, `score`, `title` (geredigeerd), `also_from` |
| `counts`, `budget`, `sources` | wat er gevraagd is, wat het kostte en hoe elke bron antwoordde |
| `audit_id` | de auditregel van dit herstel |
| `decision_owner` | altijd `mediaguard`; een andere waarde wordt geweigerd |
| `contract` | `recovery-result/1` |

Het resultaat bevat geen downloadadres, geen sleutel en geen ongeredigeerde titel. MSO start er zelf geen download
mee; het herzoek gaat nog steeds alleen via MediaGuards officiële route (`POST /wanted/{id}/search`).

## 4. Blok `indexer_engine.mediaguard_sync` in `GET /api/v1/overview`

`available`, `mode` (standaard `standalone`), `wanted_synced_at`, `wanted_sync_s`, `partial` en
`decision_owner: "mediaguard"`. Zonder meting zijn de tijdvelden leeg; de web-UI toont dan "Nog niet gemeten".

## 5. Inrichten (handeling van de eigenaar)

1. Maak in MSO een Newznab/Torznab-consument aan en bewaar de sleutel.
2. Zet in MediaGuard de inrichting op `direct` en voer twee indexers in die naar MSO wijzen: één Newznab
   (pad `/newznab/api`) en één Torznab (pad `/torznab/api`), bereik "beide", met de consumentsleutel.
3. Laat MediaGuard de inrichting toepassen; MediaGuard zet de indexers in Sonarr/Radarr.
4. Wie van Prowlarr komt: volg `PROWLARR_MIGRATION_GUIDE.md` (stap 9 en 10) zodat er geen dubbel pad blijft.

MSO voert geen van deze stappen in MediaGuard of Sonarr/Radarr zelf uit.

## 6. Testbewijs

| Proef | Soort | Wat |
|---|---|---|
| `tests/stack/mediaguard_contract.py` (CI-job `mediaguard_contract`) | contracttest tegen een gepinde MediaGuard-kern met **nep-Radarr** | de bestaande client- en API-vorm; onveranderd groen |
| `apps/core/tests/unit/test_native_wiring.py` | unit, bronnen zijn **mock** | zoekdienst, feeds en herstel via de eigen engine; `recovery_result` |
| `apps/core/tests/test_mediaguard_sync_cycle.py` | database, MediaGuard is **mock** | synchronisatiecyclus en `mediaguard_sync` |
| `apps/core/tests/test_machine_key_sessions.py` | database | vorm van `overview.indexer_engine` in de basismatrix |

Runnummers en aantallen: `TEST_RESULTS.md` §0f.

## NIET GEVALIDEERD

- De stand `direct` van MediaGuard met MSO als indexer is **niet** met een echte of gepinde MediaGuard doorlopen:
  de contracttest dekt de bestaande client, niet het inrichten van de twee feed-indexers in Sonarr/Radarr.
- Geen echte Sonarr, Radarr, MediaGuard-installatie, TrueNAS of indexer; alleen simulatoren.
- De MediaGuard-code is gelezen op één commit (zie het architectuurdocument §10.1); latere wijzigingen in
  MediaGuards inrichting zijn niet opnieuw nagelezen.
- De wijziging van de afhankelijkheidskaart (MSO wordt indexerbron voor Sonarr/Radarr) is nog niet door de
  integratie-review gegaan.
