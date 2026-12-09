-- Free-first Cost Optimizer (spoor G2-3, §13): door de beheerder ingevulde indexerkosten (los van de kosten van
-- Usenet-providers in services) en de gecontroleerde schaduwsimulaties per betaalde indexer. Een simulatie zet
-- niets uit en zegt niets op: het is een meetvenster met een vastgelegde uitkomst.
-- Verwijzingen naar sources.id zijn tekstsleutels, geen echte verwijzing (checklist §4.3).
-- migrate:up
CREATE TABLE indexer_cost_subscriptions (
    source_id      text PRIMARY KEY,                 -- sources.id (tekstsleutel)
    amount_cents   integer NOT NULL CHECK (amount_cents >= 0),
    billing_period text NOT NULL CHECK (billing_period IN ('maand', 'jaar')),
    currency       text NOT NULL DEFAULT 'EUR' CHECK (currency = 'EUR'),
    period_start   date,                             -- begin van de lopende factuurperiode
    note           text NOT NULL DEFAULT '',
    updated_by     text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE indexer_cost_simulations (
    id           bigserial PRIMARY KEY,
    source_id    text NOT NULL,                      -- sources.id (tekstsleutel)
    status       text NOT NULL DEFAULT 'loopt' CHECK (status IN ('loopt', 'gestopt')),
    planned_days integer NOT NULL CHECK (planned_days BETWEEN 1 AND 365),
    note         text NOT NULL DEFAULT '',
    started_by   text NOT NULL,
    started_at   timestamptz NOT NULL DEFAULT now(),
    stopped_by   text,
    stopped_at   timestamptz,
    result       jsonb                               -- uitkomst bij het stoppen; NULL zolang de simulatie loopt
);
-- Per indexer hooguit één lopende simulatie.
CREATE UNIQUE INDEX indexer_cost_simulations_lopend ON indexer_cost_simulations (source_id) WHERE status = 'loopt';

-- migrate:down
DROP TABLE indexer_cost_simulations;
DROP TABLE indexer_cost_subscriptions;
