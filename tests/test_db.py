from pathlib import Path

import pytest

from argospipe import db

TABLES = {
    "jobs",
    "job_sources",
    "runs",
    "run_jobs",
    "matches",
    "kits",
    "job_status",
    "schema_version",
    "fills",
}


def _tables(path: Path) -> set[str]:
    conn = db.connect(path)
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row["name"] for row in rows}


def test_new_db_reaches_latest_version(tmp_path: Path) -> None:
    path = tmp_path / "argospipe.db"
    version = db.migrate(db.connect(path))
    assert version == 10
    assert _tables(path) >= TABLES


def test_migrate_twice_is_noop(tmp_path: Path) -> None:
    path = tmp_path / "argospipe.db"
    db.migrate(db.connect(path))
    conn = db.connect(path)
    assert db.migrate(conn) == 10
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 10


def test_migration_closes_orphan_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = db.connect(tmp_path / "argospipe.db")
    older = [entry for entry in db._migrations() if entry[0] < 7]
    with monkeypatch.context() as patch:
        patch.setattr(db, "_migrations", lambda: older)
        db.migrate(conn)
    for key in ("orphan", "linked"):
        conn.execute(
            "INSERT INTO jobs (fingerprint, company, title, url, first_seen, last_seen, status)"
            " VALUES (?, 'Acme', 'Engineer', 'https://example.com', '', '', 'open')",
            (key,),
        )
    conn.execute(
        "INSERT INTO job_sources (fingerprint, source, external_id) VALUES ('linked', 'fake', '1')"
    )
    conn.commit()

    db.migrate(conn)

    statuses = dict(conn.execute("SELECT fingerprint, status FROM jobs").fetchall())
    assert statuses == {"orphan": "closed", "linked": "open"}
