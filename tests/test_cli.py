from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from argospipe.cli import app
from argospipe.config import (
    HOME_ENV,
    Config,
    Preferences,
    Profile,
    db_path,
    save_config,
    save_profile,
)
from argospipe.core.models import JobRecord
from argospipe.db import connect, migrate
from argospipe.db.repo import finish_run, job_statuses, start_run, upsert_job

runner = CliRunner()


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "run" in result.output
    assert "profile" in result.output


def test_profile_help_lists_import() -> None:
    result = runner.invoke(app, ["profile", "--help"])
    assert result.exit_code == 0
    assert "import" in result.output


def test_version_prints_package_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"argospipe {version('argospipe')}"


def test_stats_shows_runs_and_costs_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    conn = connect(db_path())
    migrate(conn)
    for kit_cost in (0.25, 0.5):
        run_id = start_run(conn, "2026-10-01T10:00:00+00:00")
        finish_run(conn, run_id, "2026-10-01T10:01:00+00:00", "finished", {}, 10, 5, 1.0, kit_cost)
    conn.commit()
    conn.close()

    result = runner.invoke(app, ["stats"])

    assert result.exit_code == 0
    assert "Runs: 2" in result.output
    assert "Matching cost: $1.2500" in result.output
    assert "Kit cost: $0.7500" in result.output


def _seed_jobs(fingerprints: list[str]) -> None:
    conn = connect(db_path())
    migrate(conn)
    for fingerprint in fingerprints:
        job = JobRecord(
            fingerprint=fingerprint,
            company="Acme",
            title="Engineer",
            first_seen="2026-10-01",
            last_seen="2026-10-01",
        )
        upsert_job(conn, job, "2026-10-01")
    conn.commit()
    conn.close()


def test_mark_sets_status_from_short_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    _seed_jobs(["abcd1234ef567890"])

    result = runner.invoke(app, ["mark", "abcd1234", "applied", "--note", "sent CV"])

    assert result.exit_code == 0, result.output
    conn = connect(db_path())
    assert job_statuses(conn) == {"abcd1234ef567890": "applied"}
    assert conn.execute("SELECT note FROM job_status").fetchone()["note"] == "sent CV"


def test_mark_without_note_keeps_previous_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    _seed_jobs(["abcd1234ef567890"])
    assert (
        runner.invoke(app, ["mark", "abcd1234", "applied", "--note", "sent to Jane"]).exit_code == 0
    )

    result = runner.invoke(app, ["mark", "abcd1234", "interview"])

    assert result.exit_code == 0, result.output
    conn = connect(db_path())
    assert job_statuses(conn) == {"abcd1234ef567890": "interview"}
    assert conn.execute("SELECT note FROM job_status").fetchone()["note"] == "sent to Jane"


def test_mark_with_note_replaces_previous_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    _seed_jobs(["abcd1234ef567890"])
    assert (
        runner.invoke(app, ["mark", "abcd1234", "applied", "--note", "sent to Jane"]).exit_code == 0
    )

    result = runner.invoke(app, ["mark", "abcd1234", "interview", "--note", "llamada el lunes"])

    assert result.exit_code == 0, result.output
    conn = connect(db_path())
    assert conn.execute("SELECT note FROM job_status").fetchone()["note"] == "llamada el lunes"


def test_job_json_shows_note_kept_after_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    save_config(Config())
    save_profile(Profile(preferences=Preferences(threshold=75, max_age_days=7)))
    _seed_jobs(["abcd1234ef567890"])
    assert (
        runner.invoke(app, ["mark", "abcd1234", "applied", "--note", "sent to Jane"]).exit_code == 0
    )
    assert runner.invoke(app, ["mark", "abcd1234", "interview"]).exit_code == 0

    result = runner.invoke(app, ["job", "abcd1234", "--json"])

    assert result.exit_code == 0, result.output
    assert '"note": "sent to Jane"' in result.output


def test_mark_fails_on_ambiguous_or_unknown_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    _seed_jobs(["abcd1234ef567890", "abcd9999ef567890"])

    ambiguous = runner.invoke(app, ["mark", "abcd", "applied"])
    unknown = runner.invoke(app, ["mark", "ffff", "applied"])

    assert ambiguous.exit_code == 1
    assert "ambiguous" in ambiguous.output
    assert unknown.exit_code == 1
    assert "No job" in unknown.output
    assert job_statuses(connect(db_path())) == {}


def test_mark_rejects_unknown_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    _seed_jobs(["abcd1234ef567890"])

    result = runner.invoke(app, ["mark", "abcd1234", "maybe"])

    assert result.exit_code != 0


def test_stats_counts_applied_and_interviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    _seed_jobs(["aa000000", "bb000000", "cc000000", "dd000000"])
    for job_id, status in [
        ("aa", "applied"),
        ("bb", "applied"),
        ("cc", "interview"),
        ("dd", "discarded"),
    ]:
        assert runner.invoke(app, ["mark", job_id, status]).exit_code == 0

    result = runner.invoke(app, ["stats"])

    assert "Applied: 2" in result.output
    assert "Interviews: 1" in result.output
