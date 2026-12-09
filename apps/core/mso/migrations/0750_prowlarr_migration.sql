-- Prowlarr Migration Assistant (spoor S7): één rij per migratieloop met de momentopname vooraf, de alleen-lezen
-- inventaris (zonder geheimen), het plan, de schaduwvergelijking, wat MSO zelf deed (voor de terugval) en het
-- verslag per stap. Verwijzingen naar andere blokken (direct_indexers.slug, backups.id, newznab_consumers.id)
-- zijn gewone sleutels in jsonb, geen echte verwijzing (checklist §4.3).
-- migrate:up
CREATE TABLE prowlarr_migrations (
    id          bigserial PRIMARY KEY,
    status      text NOT NULL DEFAULT 'bezig' CHECK (status IN ('bezig', 'afgerond', 'teruggedraaid')),
    step        integer NOT NULL DEFAULT 0 CHECK (step BETWEEN 0 AND 13),   -- laatste voltooide stap
    base_url    text NOT NULL,
    snapshot    jsonb NOT NULL DEFAULT '{}'::jsonb,   -- toestand van MSO vóór de migratie
    inventory   jsonb NOT NULL DEFAULT '{}'::jsonb,   -- alleen-lezen inventaris van Prowlarr, nooit een geheim
    plan        jsonb NOT NULL DEFAULT '[]'::jsonb,
    shadow      jsonb NOT NULL DEFAULT '{}'::jsonb,
    approval    jsonb,                                -- expliciete goedkeuring van de eigenaar (stap 7)
    effects     jsonb NOT NULL DEFAULT '{}'::jsonb,   -- wat MSO zelf deed: de invoer van de terugval
    log         jsonb NOT NULL DEFAULT '[]'::jsonb,   -- verslag per stap: wat er gebeurde en hoe het terug moet
    created_by  text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
-- Hooguit één lopende migratie tegelijk.
CREATE UNIQUE INDEX prowlarr_migrations_one_active ON prowlarr_migrations ((true)) WHERE status = 'bezig';

-- migrate:down
DROP TABLE prowlarr_migrations;
