-- Ontdekking van indexers (spoor S4): catalogusregels met herkomst en toegangsklasse, levenscyclus per regel,
-- inbox-items voor handelingen van de eigenaar en het verslag per ontdekkingsronde.
-- Verwijzingen naar andere blokken (direct_indexers.slug) zijn tekstsleutels, geen echte verwijzing (checklist §4.3).
-- migrate:up
CREATE TABLE indexer_catalog (
    id              text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    catalog         text NOT NULL,
    trust           text NOT NULL CHECK (trust IN ('meegeleverd', 'kanaal', 'beheerder')),
    catalog_version text NOT NULL,
    label           text NOT NULL,
    adapter         text NOT NULL,
    protocol        text NOT NULL CHECK (protocol IN ('usenet', 'torrent')),
    url             text NOT NULL,
    api_path        text NOT NULL DEFAULT '/api',
    languages       text[] NOT NULL DEFAULT '{}',
    categories      text[] NOT NULL DEFAULT '{}',
    scopes          text[] NOT NULL DEFAULT '{}',
    access          jsonb NOT NULL DEFAULT '{}'::jsonb,
    provenance      jsonb NOT NULL DEFAULT '{}'::jsonb,
    access_class    text NOT NULL CHECK (access_class IN ('K1', 'K2', 'K3', 'K4', 'K5', 'K6', 'K7', 'K8')),
    class_reason    text NOT NULL,
    present         boolean NOT NULL DEFAULT true,   -- stond bij de laatste keer laden nog in zijn catalogus
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- Levenscyclus los van de catalogusregel: de catalogus is opnieuw op te halen, deze stand niet.
CREATE TABLE discovery_state (
    catalog_id           text PRIMARY KEY,
    lifecycle            text NOT NULL DEFAULT 'ontdekt'
                         CHECK (lifecycle IN ('ontdekt', 'wacht_op_jou', 'proef', 'actief', 'quarantaine', 'uit')),
    reason               text NOT NULL DEFAULT '',
    approved             boolean NOT NULL DEFAULT false,   -- keuze van de eigenaar
    owner_disabled       boolean NOT NULL DEFAULT false,   -- door de eigenaar uitgezet: nooit automatisch weer aan
    duplicate_of         text,
    direct_slug          text,                             -- direct_indexers.slug (tekstsleutel)
    trial_until          timestamptz,
    ok_probes            integer NOT NULL DEFAULT 0,
    consecutive_failures integer NOT NULL DEFAULT 0,
    last_probe_at        timestamptz,
    last_error           text,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE discovery_inbox (
    id         bigserial PRIMARY KEY,
    catalog_id text NOT NULL,
    kind       text NOT NULL CHECK (kind IN ('account_nodig', 'sleutel_verlopen', 'betaling_overwegen', 'voorwaarden',
                                             'keuze_nodig', 'quarantaine_beoordelen', 'challenge_gevraagd')),
    title      text NOT NULL,
    ask        text NOT NULL,
    why        text NOT NULL,
    yields     text NOT NULL,
    if_ignored text NOT NULL,
    status     text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'afgehandeld', 'vervallen')),
    decided_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- Eén beslissing is één regel: per indexer en soort hooguit één open item.
CREATE UNIQUE INDEX discovery_inbox_open ON discovery_inbox (catalog_id, kind) WHERE status = 'open';

CREATE TABLE discovery_runs (
    id          bigserial PRIMARY KEY,
    trigger     text NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    steps       jsonb NOT NULL DEFAULT '{}'::jsonb
);

-- migrate:down
DROP TABLE discovery_runs;
DROP TABLE discovery_inbox;
DROP TABLE discovery_state;
DROP TABLE indexer_catalog;
