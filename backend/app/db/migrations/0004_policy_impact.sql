-- 0004: policy impact -- what each verified change does, and what it means per person.
--
-- Two tables, both additive; nothing existing is altered.
--
-- change_impacts      one row per (version pair, change row, extractor version):
--                     the structured extraction, computed once and reused.
-- impact_assessments  one row per (account, version pair, change row): the
--                     deterministic verdict for that account. inputs_hash
--                     covers the extraction, the account's profile and facts,
--                     and the rules version; a mismatch means the row is stale
--                     and is recomputed, never silently reused.
--
-- Version ids reference document_versions(public_id); deleting a version
-- deletes its impacts and assessments with it.

CREATE TABLE change_impacts (
    id                 BIGSERIAL   PRIMARY KEY,
    base_version_id    TEXT        NOT NULL REFERENCES document_versions(public_id) ON DELETE CASCADE,
    compare_version_id TEXT        NOT NULL REFERENCES document_versions(public_id) ON DELETE CASCADE,
    row_id             TEXT        NOT NULL,
    extractor_version  TEXT        NOT NULL,
    impact             JSONB       NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (base_version_id, compare_version_id, row_id, extractor_version)
);
CREATE INDEX change_impacts_pair ON change_impacts (base_version_id, compare_version_id);

CREATE TABLE impact_assessments (
    id                 BIGSERIAL   PRIMARY KEY,
    user_contact       TEXT        NOT NULL,
    document_id        TEXT        NOT NULL,
    base_version_id    TEXT        NOT NULL REFERENCES document_versions(public_id) ON DELETE CASCADE,
    compare_version_id TEXT        NOT NULL REFERENCES document_versions(public_id) ON DELETE CASCADE,
    row_id             TEXT        NOT NULL,
    verdict            TEXT        NOT NULL CHECK (verdict IN ('DIRECT_IMPACT', 'POSSIBLE_IMPACT',
                                                                'NO_DEMONSTRATED_IMPACT', 'INSUFFICIENT_EVIDENCE')),
    assessment         JSONB       NOT NULL,
    inputs_hash        TEXT        NOT NULL,
    assessment_version TEXT        NOT NULL,
    assessed_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    dismissed_at       TIMESTAMPTZ,
    UNIQUE (user_contact, base_version_id, compare_version_id, row_id)
);
CREATE INDEX impact_assessments_user ON impact_assessments (user_contact, verdict);
CREATE INDEX impact_assessments_pair ON impact_assessments (base_version_id, compare_version_id);
