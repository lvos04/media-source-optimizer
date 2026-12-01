# CLAUDE.md: media-source-optimizer (MSO)

Algemene regels: de CLAUDE.md van de werkmap (repo orchestrator).

## Wat dit is

Bestaande app, geen eigen dienst van het platform: beoordeelt en beheert Usenet- en torrentbronnen (SABnzbd, qBittorrent,
Prowlarr), herstel en kosten. Werkt naast MediaGuard via diens API (`apps/core/mso/connectors/mediaguard.py`) en levert
eigen Newznab/Torznab-endpoints. Python (FastAPI, psycopg, PostgreSQL), Next.js-web. Versie in `release/VERSION`.
Heeft géén enrollment bij de Hub; de Hub praat via een adapter met de bestaande routes.

## Mappen

- `apps/core/mso/` (`api`, `connectors`, `connector_api`, `domain`, `engines`, `features`, `migrations`, `backups.py`,
  `machine_keys.py`, `vault.py`), `apps/web` (Next.js), `apps/mocks` (simulatiediensten).
- `tests/stack` (teststack met simulators, contracttest tegen MediaGuard, alles-in-één-proef), `tests/vectoren`,
  `scripts/` (`bronkopie.py`, `build-images.sh`, `check_dockerfile_digests.py`, `controleer-releasetag.sh`),
  `deploy/` (`allinone`, `manifest`, `truenas`), `release/`, `docs/` (`platform-v2`, `adr`, `OPERATIONS.md`, `MEDIAGUARD_API_KEYS.md`),
  `.forgejo/scripts/`.

## Commando's (zoals de CI, `.forgejo/workflows/ci.yaml`)

- `make lint`: `ruff check apps/core apps/mocks tests/stack scripts` en `python scripts/bronkopie.py controleer`.
- `make test` (lint plus `pytest -q -p no:warnings` in `apps/core`); de CI draait de kern met PostgreSQL 16 via
  `.forgejo/scripts/kernproef.sh`.
- Web: `bash .forgejo/scripts/webproef.sh web` (Peil, typen, lint, unittests, build, Node 22); browsertests `webproef.sh e2e`.
- `python scripts/check_dockerfile_digests.py`; `python scripts/bronkopie.py vergelijk --online`.
- `make images`, `make stack`, `make e2e` en `.forgejo/scripts/alles-in-een.sh`.

## Zwaar (stackslot)

Kernproef met PostgreSQL, `make images`, `make stack`, `make e2e` (Playwright, minimaal 237 tests), de contractstack tegen
MediaGuard (`tests/stack/mediaguard_contract.py`), de alles-in-één-proef en de smoketest met simulatiediensten (docker
compose). Via `.lokaal/stackslot nice -n 10 <cmd>`. Ruff en `bronkopie.py controleer` zijn licht.

## Interfaces (deel 2 van het projectoverzicht)

- **MediaGuard:** de MSO-client leest en schrijft MediaGuard via diens API. Contracttest in beide richtingen
  (`tests/stack/mediaguard_contract.py` tegen een gepinde MediaGuard-core met nep-Radarr; MediaGuard heeft `tests/contract/mso`).
  Wijziging aan de client of API-vorm raakt MediaGuard.
- **Hub-adapter** (`ai-server-manager/apps/api/src/hub/adapters/mso.py`): machine-sleutel met scopes; de Hub-CI pint de
  MSO-kern (job `mso`, handtekeningproef). Wijzig machine-sleutels, scopes en handtekeningen niet onaangekondigd.
- **Pins en kopieën:** contractkopie 1.3 en Peil-kopie (`scripts/bronkopie.py`), validatorpin `ASF_COMMIT` in
  `.forgejo/workflows/broncontroles.yaml`. Nooit lokaal aanpassen; bijwerken is een orchestratiestap (skill `contractkopie-pins`).
- Poort 38081 (ingebouwde PostgreSQL); poortwijziging is een interface-wijziging.

## Valkuilen

- `broncontroles.yaml` (contractpin en strikte manifestvalidatie) draait alleen handmatig: draai het zelf bij pin- of manifestwerk.
- Gegevensherstel vervangt tabellen (`pg_restore`) en verwijdert bewaartabellen (`backups.py`); de header-index wordt
  volledig geleegd (`features/usenet/headerindex/engine.py`). Alleen toevoegende migraties, met voor/na-proef.
- `make down` en de teststack ruimen alleen eigen compose-projecten op; gebruik nooit prune.
- Tests en standaardwaarden verwijzen naar een gepubliceerde MediaGuard-image met oud registeradres (risico X3 in het overzicht).
- Niets op een echte NAS of mediaserver gevalideerd.

## CI (Forgejo, sinds de CI-belastingronde)

- **Snelle set** bij elke push op `ccr-*`: `python` (ruff, kopieën, pytest met PostgreSQL), `web` en de
  MediaGuard-contracttest `mediaguard_contract`, plus `broncontroles.yaml` (bronvergelijking, manifest).
- **Volledige set** (ook `images`, `allinone`, `stack`, `e2e`) alleen bij een pull request, een push naar `main` of
  `hotfix-*`, een tag en `workflow_dispatch`. `release.yaml` is ongewijzigd.
- Een push die alleen `.lokaal/**`, de notities in de hoofdmap (`CLAUDE.md`, `README.md`, `CHANGELOG.md`, ...) of
  `docs/dev`, `docs/adr`, `docs/runbooks` raakt, start geen run. Andere docs (o.a. `docs/platform-v2`, `docs/*.md`,
  `deploy/truenas/*.md`, `design/`) worden door tests gelezen en starten wel een run.
- **Afvinkroute:** definitief afvinken op ccr vereist een groene run met de volledige set: `ci.sh start
  media-source-optimizer ccr-c133d7a0-kuz1cv ci.yaml` en daarna `VOLLEDIG=1 ci.sh wacht media-source-optimizer
  <getoonde tip-sha>`, of de groene PR. Nooit `release.yaml` handmatig starten. Een groene ccr-push bewijst alleen de snelle set.
- **`[skip ci]`** alleen bij commits zonder code- of configwijziging (geen bron, test, workflow, manifest, pin of script).
