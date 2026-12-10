CREATE TABLE fills (
    fingerprint     TEXT NOT NULL REFERENCES jobs (fingerprint) ON DELETE CASCADE,
    fields_hash     TEXT NOT NULL,
    answers_version TEXT NOT NULL,
    prompt_version  TEXT NOT NULL,
    model           TEXT NOT NULL,
    result          TEXT NOT NULL,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    cost_usd        REAL NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    UNIQUE (fingerprint, fields_hash, answers_version, prompt_version, model)
);
