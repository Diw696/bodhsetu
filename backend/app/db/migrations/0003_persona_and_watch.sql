-- NiyamSetu — persona memory and Policy Watch.
--
-- Additive only: four new tables, nothing existing is altered.
--
-- Rows are keyed by the account's `contact`, as `user_documents` already is.
-- There is deliberately no foreign key to `app_users`: that table is created
-- at runtime by the auth module, not by a migration, so a migration cannot
-- depend on it existing. Every query filters on the signed-in contact.

BEGIN;

-- What a user has told the assistant about themselves.
--
-- A fact read out of a chat message is stored as 'proposed' and is used for
-- nothing until the user confirms it. A proposal and a confirmed value for the
-- same key can coexist, so "you said 3 lakh before, now 4 lakh?" is possible.
CREATE TABLE user_facts (
    user_contact TEXT        NOT NULL,
    fact_key     TEXT        NOT NULL,
    status       TEXT        NOT NULL CHECK (status IN ('proposed', 'confirmed')),
    value        TEXT        NOT NULL,
    source       TEXT        NOT NULL CHECK (source IN ('chat', 'manual')),
    said         TEXT,                 -- the user's own words, shown back to them
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_contact, fact_key, status)
);

-- Opt-in: alerts go only to accounts that chose to follow a document.
CREATE TABLE watch_follows (
    user_contact       TEXT        NOT NULL,
    document_public_id TEXT        NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_checked_at    TIMESTAMPTZ,
    PRIMARY KEY (user_contact, document_public_id)
);

-- One execution of the agent workflow, with its trace as it happens.
CREATE TABLE watch_runs (
    id                 BIGSERIAL PRIMARY KEY,
    user_contact       TEXT        NOT NULL,
    document_public_id TEXT        NOT NULL,
    trigger            TEXT        NOT NULL CHECK (trigger IN ('upload', 'source_check', 'scheduled')),
    status             TEXT        NOT NULL CHECK (status IN ('running', 'changed', 'no_change', 'failed')),
    steps              JSONB       NOT NULL DEFAULT '[]',
    result             JSONB       NOT NULL DEFAULT '{}',
    started_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at        TIMESTAMPTZ
);
CREATE INDEX watch_runs_user_idx ON watch_runs (user_contact, started_at DESC);

CREATE TABLE watch_alerts (
    id                 BIGSERIAL PRIMARY KEY,
    user_contact       TEXT        NOT NULL,
    document_public_id TEXT        NOT NULL,
    base_version_id    TEXT        NOT NULL,
    new_version_id     TEXT        NOT NULL,
    headline           TEXT        NOT NULL,
    body               JSONB       NOT NULL DEFAULT '{}',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    read_at            TIMESTAMPTZ,
    -- The same change is announced to a person once.
    UNIQUE (user_contact, base_version_id, new_version_id)
);

COMMIT;
