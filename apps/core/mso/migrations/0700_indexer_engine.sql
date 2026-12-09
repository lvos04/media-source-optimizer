-- Native Indexer Engine (spoor S1, geactiveerd in golf 2): uitbreiding van direct_indexers (architectuur §8) en de
-- stand van de stroomonderbreker per bron. Alleen toevoegend; bestaande rijen en INSERTs blijven werken.

-- migrate:up
ALTER TABLE direct_indexers
    ADD COLUMN adapter       text,   -- leeg = de bestaande soort in kind (bestaande INSERTs blijven werken)
    ADD COLUMN definition_id text,
    ADD COLUMN access_class  text NOT NULL DEFAULT 'K7'
        CHECK (access_class IN ('K1','K2','K3','K4','K5','K6','K7','K8')),
    ADD COLUMN lifecycle     text NOT NULL DEFAULT 'actief'
        CHECK (lifecycle IN ('ontdekt','wacht_op_jou','proef','actief','quarantaine','uit')),
    ADD COLUMN auth_kind     text NOT NULL DEFAULT 'api_key'
        CHECK (auth_kind IN ('none','api_key','header','cookie_door_gebruiker','login_formulier')),
    ADD COLUMN origin        text NOT NULL DEFAULT 'handmatig'
        CHECK (origin IN ('handmatig','ontdekking','migratie')),
    ADD COLUMN trial_until   timestamptz;
-- Bestaande rijen zijn door een beheerder ingevoerd: eigen beheer (K7), levenscyclus actief.

CREATE TABLE indexer_breakers (
    source_id   text PRIMARY KEY,
    state       text NOT NULL DEFAULT 'closed' CHECK (state IN ('closed','open','half_open')),
    failures    integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
    opens       integer NOT NULL DEFAULT 0 CHECK (opens >= 0),
    open_until  timestamptz,
    last_reason text NOT NULL DEFAULT '',
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- migrate:down
DROP TABLE indexer_breakers;
ALTER TABLE direct_indexers
    DROP COLUMN trial_until, DROP COLUMN origin, DROP COLUMN auth_kind, DROP COLUMN lifecycle,
    DROP COLUMN access_class, DROP COLUMN definition_id, DROP COLUMN adapter;
