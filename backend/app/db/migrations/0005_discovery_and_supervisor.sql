-- 0005: policy discovery and the Supervisor's audit trail.
--
-- Three tables, all additive; nothing existing is altered.
--
-- discovered_documents  one row per candidate URL found by a search. A search
--                       hit is never "verified" by being found: status moves
--                       DISCOVERED -> PENDING_VERIFICATION -> VERIFIED -> PROCESSED,
--                       or to REJECTED with a reason. SUPERSEDED is set only
--                       from official evidence, never inferred from a date.
--                       Shared across accounts: it records facts about a public
--                       URL, not about who searched for it.
-- supervisor_runs       one row per coordinated AI operation (Ask, impact,
--                       discovery): intent, steps, models, timings, tokens,
--                       verification, failure. account_ref is a one-way hash of
--                       the account, never the contact itself; no question
--                       text, profile value, token or key is stored.
-- app_events            application events the Supervisor reacts to (document
--                       uploaded, discovered, verified, ingested; profile
--                       updated; citation check failed), same privacy rule.

CREATE TABLE discovered_documents (
    id               BIGSERIAL   PRIMARY KEY,
    url              TEXT        NOT NULL UNIQUE,
    host             TEXT        NOT NULL,
    title            TEXT,
    snippet          TEXT,
    authority        TEXT,
    authority_basis  TEXT,                    -- registry | domain | document_text
    publication_date DATE,
    date_basis       TEXT,                    -- registry | document_text
    reference_no     TEXT,
    content_type     TEXT,                    -- pdf | html | unknown
    found_via        TEXT        NOT NULL,    -- registry | tavily | exa
    status           TEXT        NOT NULL CHECK (status IN ('DISCOVERED', 'PENDING_VERIFICATION', 'VERIFIED',
                                                            'PROCESSED', 'SUPERSEDED', 'REJECTED')),
    status_reason    TEXT,
    checksum         CHAR(64),
    page_count       INTEGER,
    document_id      TEXT,                    -- documents.public_id once ingested
    version_id       TEXT,
    first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    checked_at       TIMESTAMPTZ
);
CREATE INDEX discovered_documents_status ON discovered_documents (status);

CREATE TABLE supervisor_runs (
    id            BIGSERIAL   PRIMARY KEY,
    request_id    TEXT        NOT NULL UNIQUE,
    account_ref   TEXT,
    operation     TEXT        NOT NULL,       -- ask | impact | discovery
    intents       JSONB       NOT NULL DEFAULT '[]',
    steps         JSONB       NOT NULL DEFAULT '[]',
    models        JSONB       NOT NULL DEFAULT '[]',
    status        TEXT        NOT NULL,       -- ok | degraded | failed
    verification  JSONB       NOT NULL DEFAULT '{}',
    failure       TEXT,
    duration_ms   REAL        NOT NULL DEFAULT 0,
    llm_calls     INTEGER     NOT NULL DEFAULT 0,
    prompt_tokens INTEGER     NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    schema_version TEXT       NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX supervisor_runs_created ON supervisor_runs (created_at DESC);

CREATE TABLE app_events (
    id          BIGSERIAL   PRIMARY KEY,
    kind        TEXT        NOT NULL,
    account_ref TEXT,
    request_id  TEXT,
    detail      JSONB       NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX app_events_created ON app_events (created_at DESC);
