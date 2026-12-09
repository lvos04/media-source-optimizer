-- Indexerdefinities en het wijzigingslog van de Update Manager (spoor S3, geactiveerd in golf 2). Alleen toevoegend.
-- De Update Manager bewaart zijn stand nog in system_state (updater.StateStore); deze tabellen zijn de bestemming.
-- indexer_catalog hoort bij spoor S4 (0720) en staat hier bewust niet.

-- migrate:up
CREATE TABLE indexer_definitions (
    id             text NOT NULL CHECK (id ~ '^[a-z0-9][a-z0-9-]{0,39}$'),
    version        integer NOT NULL CHECK (version >= 1),
    sha256         text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    schema_version integer NOT NULL,
    register       text NOT NULL,
    trust          text NOT NULL CHECK (trust IN ('meegeleverd', 'kanaal', 'beheerder')),
    state          text NOT NULL CHECK (state IN ('staged', 'canary', 'actief', 'vorige', 'quarantaine', 'ingetrokken')),
    reason         text NOT NULL DEFAULT '',
    releasable     boolean NOT NULL DEFAULT false,
    lan            boolean NOT NULL DEFAULT false,
    content        text NOT NULL DEFAULT '',          -- opnieuw op te halen: zonder data in de dump, mét versie en SHA-256
    provenance     jsonb,                             -- bron, versie, ophaaldatum, licentie (SPDX), SHA-256, aangepast
    changes        jsonb NOT NULL DEFAULT '[]'::jsonb, -- gewijzigde velden ten opzichte van de vorige versie
    stats          jsonb NOT NULL DEFAULT '{}'::jsonb,
    baseline       jsonb,
    watch_until    timestamptz,
    added_at       timestamptz NOT NULL DEFAULT now(),
    state_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id, version)
);
-- Hooguit één actieve en één kanarieversie per definitie.
CREATE UNIQUE INDEX indexer_definitions_one_active ON indexer_definitions (id) WHERE state = 'actief';
CREATE UNIQUE INDEX indexer_definitions_one_canary ON indexer_definitions (id) WHERE state = 'canary';

CREATE TABLE definition_updates (
    id           bigserial PRIMARY KEY,
    register     text NOT NULL,
    serial       bigint,
    manifest_sha text,
    definition   text,                                -- leeg = regel over de hele ronde
    from_version integer,
    to_version   integer,
    phase        text NOT NULL,                       -- ronde | staged | canary | actief | quarantaine | ingetrokken
    outcome      text NOT NULL,
    reason       text NOT NULL DEFAULT '',            -- ook de terugvalreden
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX definition_updates_definition ON definition_updates (definition, id DESC);

-- migrate:down
DROP TABLE definition_updates;
DROP TABLE indexer_definitions;
