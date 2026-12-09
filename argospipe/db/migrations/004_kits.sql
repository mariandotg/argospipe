CREATE TABLE kits (
    fingerprint     TEXT NOT NULL REFERENCES jobs (fingerprint) ON DELETE CASCADE,
    text_hash       TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    prompt_version  TEXT NOT NULL,
    result          TEXT NOT NULL,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    UNIQUE (fingerprint, text_hash, profile_version, prompt_version)
);

ALTER TABLE runs ADD COLUMN kit_cost_usd REAL NOT NULL DEFAULT 0;
