from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from argospipe.cli import app
from argospipe.config import HOME_ENV, db_path
from argospipe.db import connect, migrate
from argospipe.db.repo import finish_run, start_run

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
