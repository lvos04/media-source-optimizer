# Overstappen van Prowlarr naar de eigen indexers van MSO

**Status: Bezig.** Handleiding bij de overstaphulp op de branch `feat/prowlarr-vervanging`. Het ontwerp staat in
`INDEXER_ENGINE_ARCHITECTURE.md` §11. De hulp is alleen tegen een gesimuleerde Prowlarr (mock) beproefd; zie
"NIET GEVALIDEERD" onderaan.

## Vooraf

- **MSO verwijdert, stopt of leegt Prowlarr nooit.** Stoppen of verwijderen doet u zelf, na stap 13.
- MSO neemt **geen sleutels** uit Prowlarr over (Prowlarr maskeert ze). U voert elke sleutel zelf opnieuw in.
- Een verse installatie zonder Prowlarr heeft deze hulp niet nodig en werkt volledig zonder.
- Overstappen is niet verplicht: MSO blijft ook naast Prowlarr werken.
- Elke stap legt vast wat hij deed en hoe het terug moet. Terugdraaien raakt alleen wat MSO zelf deed.

## Waar

Web-UI: **NZB-indexers** of **Torrent-indexers** → **Prowlarr-overstap**. API (beheerder):

| Route | Doel |
|---|---|
| `GET /api/v1/prowlarr-migration` | overzicht en lopende overstap |
| `POST /api/v1/prowlarr-migration/start` | overstap beginnen |
| `GET /api/v1/prowlarr-migration/{id}` en `/{id}/preview` | stand en preview |
| `POST /api/v1/prowlarr-migration/{id}/steps/{n}` | stap `n` uitvoeren (alleen de huidige of de volgende) |
| `POST /api/v1/prowlarr-migration/{id}/indexers/{prowlarr_id}/secret` | sleutel voor één indexer invoeren |
| `POST /api/v1/prowlarr-migration/{id}/rollback` | terugdraaien |

## De dertien stappen

| # | Stap | Wie schrijft waar | Terug |
|---|---|---|---|
| 1 | Voorcontrole | nergens | — |
| 2 | Momentopname (back-up van MSO) en alleen-lezen inventaris van Prowlarr | MSO | back-up terugzetten |
| 3 | Koppelen: per Prowlarr-indexer de eigen tegenhanger, of "blijft achter" | MSO | plan wissen |
| 4 | Toegang en geheimen: u voert per indexer de sleutel in | MSO | sleutels wissen |
| 5 | Eigen indexers aanmaken in de stand `proef` | MSO | aangemaakte indexers verwijderen of uitzetten |
| 6 | Testen en schaduwvergelijking: dezelfde vragen via Prowlarr en via de eigen indexers | MSO (metingen) | — |
| 7 | Poort en goedkeuring: uitdrukkelijk akkoord op de preview en op wat achterblijft | — | — |
| 8 | Eigen indexers activeren; Prowlarr blijft als bron aan | MSO | terug naar `proef` |
| 9 | Feeds klaarzetten: consument aanmaken; u voert de twee regels in MediaGuard in | MSO (consument); MediaGuard door u | consument intrekken |
| 10 | Dubbel pad opheffen: u zet in Prowlarr de synchronisatie naar Sonarr/Radarr uit | Prowlarr, door u | u zet het weer aan |
| 11 | Prowlarr als zoekbron in MSO uitzetten | MSO | instelling weer aan |
| 12 | Observatie en zelfstandigheidscontrole (taak `prowlarr_migration.observe`, elk uur beoordeeld) | MSO | — |
| 13 | Afsluiten: koppeling op "niet gebruikt"; advies dat Prowlarr gestopt kan worden | MSO | koppeling weer inschakelen |

Stap 7 gaat niet door zonder uw uitdrukkelijke goedkeuring. Indexers zonder eigen tegenhanger blijven in de lijst
"blijft achter" staan; u beslist of u dat gat aanvaardt.

## Wat u zelf doet

- **Stap 4:** per indexer de sleutel invoeren. Voor een bron met een account bij een derde maakt MSO geen account
  aan en aanvaardt het geen voorwaarden.
- **Stap 9:** in MediaGuard de inrichting op `direct` zetten met de twee MSO-feeds
  (zie `MEDIAGUARD_NATIVE_INTEGRATION.md` §5). MSO toont de regels maar schrijft niet in MediaGuard.
- **Stap 10:** in Prowlarr de synchronisatie naar Sonarr/Radarr uitzetten. MSO controleert alleen-lezen of het zo is.
- **Na stap 13:** Prowlarr stoppen of verwijderen, als u dat wilt.

## Terugdraaien

`POST …/{id}/rollback` (of de knop in de web-UI) loopt de stappen in omgekeerde volgorde af. Voor de stappen 9 en
10 krijgt u een instructie: dat zijn uw handelingen in MediaGuard en Prowlarr. De overzichtstegel "Prowlarr"
toont of MSO Prowlarr nog gebruikt (`geen`, `gedeeltelijk`, `volledig`).

## Wat niet overgaat

- Prowlarr-indexers op basis van een definitie zonder tegenhanger in de catalogus van MSO. De meegeleverde
  catalogus is nu leeg (zie `AUTONOMOUS_INDEXER_DISCOVERY.md` §7); in de praktijk gaan dus alleen generieke
  Newznab- en Torznab-indexers over, plus wat een beheerder zelf als catalogus aanlevert.
- App-synchronisatie, *Applications* en tags van Prowlarr: bewust niet nagebouwd
  (`PROWLARR_FEATURE_PARITY.md`, F-30 en F-31).
- Statistiek en geschiedenis uit Prowlarr; MSO begint zijn eigen metingen in de proefstand.

## Testbewijs

`apps/core/tests/unit/test_prowlarr_migration_flow.py` en `test_prowlarr_migration_inventory.py` (Prowlarr is een
**mock**); web: `apps/web/tests/unit/indexerbeheer.test.tsx`. Runnummers en aantallen: `TEST_RESULTS.md` §0f.

## NIET GEVALIDEERD

- Geen echte Prowlarr, MediaGuard, Sonarr, Radarr, indexer of TrueNAS-installatie; alleen simulatoren.
- De stappen 9 en 10 (handelingen in MediaGuard en Prowlarr) zijn niet end-to-end doorlopen.
- De schaduwvergelijking is niet met echt zoekverkeer gemeten; de drempels van de poort zijn ontwerpwaarden.
- Een volledige observatieperiode (standaard 14 dagen) is niet doorlopen.
