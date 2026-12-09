-- Autonoom indexeronderhoud (golf 2, spoor G2-2; architectuur §12 en inbox §5.5): stand per indexer met de
-- handmatige keuze, het beslissingenlog met terugdraai-momentopname, de eigen inboxmarkeringen en het cyclusverslag.
-- Alleen toevoegend. Verwijzingen naar andere blokken (direct_indexers.slug, indexer_catalog.id, discovery_inbox.id)
-- zijn tekstsleutels, geen echte verwijzing (checklist §4.3).
-- migrate:up
CREATE TABLE indexer_autopilot_state (
    slug             text PRIMARY KEY,
    manual_override  boolean NOT NULL DEFAULT false,   -- keuze van de eigenaar: nooit automatisch wijzigen
    override_reason  text NOT NULL DEFAULT '',
    override_by      text,
    status           text NOT NULL DEFAULT 'normaal' CHECK (status IN ('normaal', 'uit', 'geblokkeerd')),
    spared_until     timestamptz,                      -- ontzien tot dit moment (tijdelijke storing of quotum)
    next_retest_at   timestamptz,
    ok_retests       integer NOT NULL DEFAULT 0,
    priority         integer,                          -- zoekvolgorde op basis van de score (1 = eerst)
    expected_enabled boolean,                          -- wat het onderhoud het laatst zelf instelde
    last_change_at   timestamptz,
    changes          jsonb NOT NULL DEFAULT '[]'::jsonb,
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE indexer_autopilot_cycles (
    id          bigserial PRIMARY KEY,
    trigger     text NOT NULL,
    actor       text NOT NULL,
    mode        text NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    summary     jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE indexer_autopilot_actions (
    id              bigserial PRIMARY KEY,
    cycle_id        bigint,
    slug            text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('ontzien', 'uitschakelen', 'heractiveren', 'prioriteit', 'activeren',
                                                  'definitie_bijwerken', 'blokkeren', 'overlap')),
    risk            text NOT NULL CHECK (risk IN ('advies', 'automatisch_veilig', 'toestemming_nodig')),
    mode            text NOT NULL CHECK (mode IN ('alleen_lezen', 'advies', 'automatisch_veilig',
                                                  'toestemming_nodig')),
    status          text NOT NULL CHECK (status IN ('advies', 'wacht_op_toestemming', 'uitgevoerd', 'teruggedraaid',
                                                    'mislukt', 'afgewezen')),
    reason          text NOT NULL,
    evidence        jsonb NOT NULL DEFAULT '{}'::jsonb,
    change          jsonb NOT NULL DEFAULT '{}'::jsonb,
    snapshot        jsonb NOT NULL DEFAULT '{}'::jsonb,   -- stand vóór de wijziging, voor het terugdraaien
    rollback_status text NOT NULL DEFAULT 'niet_mogelijk'
                    CHECK (rollback_status IN ('mogelijk', 'niet_mogelijk', 'teruggedraaid')),
    rollback_reason text,
    rolled_back_by  text,
    rolled_back_at  timestamptz,
    evaluate_after  timestamptz,                          -- experiment: moment van de nameting
    outcome         text CHECK (outcome IN ('behouden', 'teruggedraaid')),
    actor           text NOT NULL,
    decided_by      text,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX indexer_autopilot_actions_status ON indexer_autopilot_actions (status, id DESC);

-- Markering van een inbox-item door de eigenaar: 'a-<actie-id>' of 'd-<discovery_inbox.id>'.
CREATE TABLE indexer_autopilot_inbox (
    item_id      text PRIMARY KEY CHECK (item_id ~ '^[ad]-[0-9]+$'),
    status       text NOT NULL CHECK (status IN ('gesluimerd', 'weggezet', 'goedgekeurd')),
    snooze_until timestamptz,
    decided_by   text NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- migrate:down
DROP TABLE indexer_autopilot_inbox;
DROP TABLE indexer_autopilot_actions;
DROP TABLE indexer_autopilot_cycles;
DROP TABLE indexer_autopilot_state;
