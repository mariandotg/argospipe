CREATE TABLE notifications (
    fingerprint TEXT PRIMARY KEY REFERENCES jobs (fingerprint) ON DELETE CASCADE,
    notified_at TEXT NOT NULL
);
