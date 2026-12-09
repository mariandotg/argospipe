CREATE TABLE job_status (
    fingerprint TEXT PRIMARY KEY REFERENCES jobs (fingerprint) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (status IN ('applied', 'interview', 'discarded')),
    note        TEXT,
    updated_at  TEXT NOT NULL
);
