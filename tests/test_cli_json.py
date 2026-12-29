import json
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from argospipe import cli, sarto
from argospipe.config import (
    HOME_ENV,
    Config,
    Preferences,
    Profile,
    db_path,
    kit_version,
    load_config,
    load_profile,
    profile_version,
    save_config,
    save_profile,
)
from argospipe.core.models import JobRecord
from argospipe.db import connect, migrate
from argospipe.db.repo import add_job_source, save_kit, save_match, set_job_status, upsert_job
from argospipe.llm.common import KIT_PROMPT_VERSION, PROMPT_VERSION
from argospipe.llm.schemas import ApplicationKit, MatchResult

VISIBLE = "abcd1234ef567890"
APPLIED = "abcd2345ef567890"
SECOND = "bcde1234ef567890"
CLOSED = "cdef1234ef567890"
UNMATCHED = "defa1234ef567890"
DISCARDED = "efab1234ef567890"
DESCRIPTION = "Desarrollá APIs.\nDocumentá el servicio."
CV_CONTENT = "Fake CV contents"
CV_VARIANT = "backend"
KIT = ApplicationKit(cv_variant=CV_VARIANT, note="Fits.", recruiter_message="Hola.")
OFFER_URL = "https://example.com/jobs/1"
UPDATED_AT = "2026-12-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_ENV, str(tmp_path))
    save_config(Config())
    save_profile(Profile(preferences=Preferences(threshold=75, max_age_days=7)))


def _invoke(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "argospipe", *args], capture_output=True, text=True
    )


@pytest.fixture
def offers(tmp_path: Path) -> None:
    config = load_config()
    profile = load_profile()
    cv_es = tmp_path / "backend-es.pdf"
    cv_es.write_text(CV_CONTENT, encoding="utf-8")
    profile.cv_variants = {CV_VARIANT: ["Python"]}
    profile.cv_files = {CV_VARIANT: {"en": tmp_path / "backend-en.pdf", "es": cv_es}}
    save_profile(profile)
    version = profile_version(profile)
    now = datetime.now(UTC)
    recent = now.isoformat()
    old = (now - timedelta(days=8)).isoformat()
    with closing(connect(db_path())) as conn:
        migrate(conn)
        for fingerprint, score in [
            (VISIBLE, 90),
            (APPLIED, 99),
            (SECOND, 80),
            (CLOSED, 100),
            (UNMATCHED, None),
            (DISCARDED, 92),
            ("fa01", 74),
            ("fa02", 91),
            ("fa03", 92),
        ]:
            offer = JobRecord(
                fingerprint=fingerprint,
                company="Ejemplo Tech",
                title="Backend Engineer",
                url=OFFER_URL,
                description=None if fingerprint == UNMATCHED else DESCRIPTION,
                text_hash="hash",
                lang="es" if fingerprint == VISIBLE else "pt",
                first_seen=recent,
                last_seen=recent,
                posted_at=old if fingerprint == "fa03" else recent,
                status="closed" if fingerprint == CLOSED else "open",
            )
            upsert_job(conn, offer, recent)
            if score is not None:
                match = MatchResult(
                    score=score,
                    seniority_match="match",
                    remote_eligible="no" if fingerprint == "fa02" else "yes",
                    summary="Fits.",
                )
                save_match(
                    conn,
                    fingerprint,
                    "hash",
                    version,
                    PROMPT_VERSION,
                    config.model,
                    config.provider,
                    match,
                    0,
                    0,
                    recent,
                )
            if fingerprint in (VISIBLE, APPLIED, CLOSED):
                save_kit(
                    conn,
                    fingerprint,
                    "hash",
                    kit_version(version, profile.cv_variants),
                    KIT_PROMPT_VERSION,
                    KIT,
                    0,
                    0,
                    recent,
                )
        add_job_source(conn, VISIBLE, "file", "1", OFFER_URL)
        set_job_status(conn, APPLIED, "applied", None, UPDATED_AT)
        set_job_status(conn, DISCARDED, "discarded", None, UPDATED_AT)
        set_job_status(conn, VISIBLE, "interview", "Round two", UPDATED_AT, 12.5)
        conn.commit()


def test_empty_inbox_json() -> None:
    result = _invoke("inbox", "--json")

    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == {
        "ok": True,
        "warnings": [],
        "threshold": 75,
        "count": 0,
        "jobs": [],
    }


def test_inbox_filters_orders_and_limits_entries(offers: None, tmp_path: Path) -> None:
    result = _invoke("inbox", "--json")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) == 1
    assert CV_CONTENT not in result.stdout
    data = json.loads(result.stdout)
    assert data["count"] == 2
    primary, secondary = data["jobs"]
    assert primary["id"] == VISIBLE
    job_data = primary["job"]
    assert set(job_data) == set(JobRecord.model_fields) - {"description", "text_hash"}
    assert job_data["company"] == "Ejemplo Tech"
    assert MatchResult.model_validate(primary["result"]).score == 90
    assert primary["kit"] == KIT.model_dump()
    assert primary["cv"] == {
        "variant": CV_VARIANT,
        "langs": ["en", "es"],
        "path": str(tmp_path / "backend-es.pdf"),
        "exists": True,
    }
    assert primary["status"] == {
        "status": "interview",
        "note": "Round two",
        "updated_at": UPDATED_AT,
        "minutes": 12.5,
    }
    assert secondary["id"] == SECOND
    assert secondary["kit"] is secondary["cv"] is secondary["status"] is None

    limited = _invoke("inbox", "--all", "--limit", "3", "--json")
    assert limited.returncode == 0, limited.stderr
    limited_data = json.loads(limited.stdout)
    assert limited_data["count"] == 3
    applied, discarded, visible = limited_data["jobs"]
    assert (applied["id"], discarded["id"], visible["id"]) == (APPLIED, DISCARDED, VISIBLE)
    assert applied["cv"] == {
        "variant": CV_VARIANT,
        "langs": ["en", "es"],
        "path": str(tmp_path / "backend-en.pdf"),
        "exists": False,
    }


@pytest.mark.parametrize("json_first", [True, False])
def test_job_json_contains_full_details(offers: None, json_first: bool) -> None:
    prefix = VISIBLE[:8]
    args = ("--json", prefix) if json_first else (prefix, "--json")
    result = _invoke("job", *args)

    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["warnings"] == []
    assert data["id"] == VISIBLE
    assert data["job"]["description"] == DESCRIPTION
    assert "text_hash" not in data["job"]
    assert data["result"]["score"] == 90
    assert data["in_inbox"] is True
    assert data["sources"] == [{"source": "file", "external_id": "1"}]


@pytest.mark.parametrize("fingerprint", [CLOSED, UNMATCHED, APPLIED])
def test_job_can_show_offers_outside_the_inbox(offers: None, fingerprint: str) -> None:
    result = _invoke("job", fingerprint, "--json")

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["id"] == fingerprint
    assert data["in_inbox"] is False
    if fingerprint in (CLOSED, UNMATCHED):
        assert data["result"] is data["kit"] is data["cv"] is data["status"] is None
    if fingerprint == CLOSED:
        assert data["job"]["status"] == "closed"
    if fingerprint == UNMATCHED:
        assert data["job"]["description"] is None
        assert any("description" in message.lower() for message in data["warnings"])
    if fingerprint == APPLIED:
        assert data["result"]["score"] == 99
        assert data["status"]["status"] == "applied"


def test_inbox_and_job_text_output(offers: None) -> None:
    listing = _invoke("inbox", "--limit", "1")
    detail = _invoke("job", VISIBLE[:8])
    unmatched = _invoke("job", UNMATCHED)

    assert listing.returncode == detail.returncode == unmatched.returncode == 0
    for value in (VISIBLE[:8], "90", "Ejemplo Tech", "Backend Engineer"):
        assert value in listing.stdout
        assert value in detail.stdout
    assert SECOND[:8] not in listing.stdout
    assert DESCRIPTION in detail.stdout
    assert "description" in unmatched.stderr.lower()


@pytest.mark.parametrize("job_id, message", [("ffff", "No job"), ("abcd", "ambiguous")])
def test_job_id_errors(offers: None, job_id: str, message: str) -> None:
    result = _invoke("job", job_id, "--json")

    assert result.returncode == 1
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) == 1
    data = json.loads(result.stdout)
    assert data["ok"] is False
    (error,) = data["errors"]
    assert error["field"] == "job_id"
    assert message in error["message"]


@pytest.mark.parametrize(
    "args, message, field",
    [
        (("inbox", "--unknown", "--json"), "No such option", None),
        (("inbox", "--json", "--unknown"), "No such option", None),
        (("job", "--json"), "Missing argument", "job_id"),
        (("inbox", "--json", "--limit"), "requires an argument", "limit"),
        (("inbox", "--json", "--limit", "-1"), "Invalid value", "limit"),
    ],
)
def test_json_usage_errors(args: tuple[str, ...], message: str, field: str | None) -> None:
    result = _invoke(*args)

    assert result.returncode == 2
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) == 1
    data = json.loads(result.stdout)
    assert data["ok"] is False
    (error,) = data["errors"]
    assert message in error["message"]
    if field is not None:
        assert error["field"] == field


def test_usage_error_without_json_stays_text() -> None:
    result = _invoke("job")

    assert result.returncode == 2
    assert result.stdout == ""
    assert "Missing argument" in result.stderr


def test_console_script_propagates_json_usage_error() -> None:
    script = Path(sys.executable).with_name("argospipe")
    result = subprocess.run([script, "job", "--json"], capture_output=True, text=True)

    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["errors"][0]["field"] == "job_id"


@pytest.mark.parametrize(
    "args, json_output",
    [
        (["run", "--dry-run", "--json"], True),
        (["run", "--dry-run", "--no-open"], False),
        (["report", "--no-open"], False),
        (["serve"], False),
        (["inbox", "--json"], True),
        (["inbox"], False),
        (["job", VISIBLE, "--json"], True),
        (["job", VISIBLE], False),
    ],
)
def test_cv_resolution_warnings(
    offers: None, monkeypatch: pytest.MonkeyPatch, args: list[str], json_output: bool
) -> None:
    warning = "CV resolution warning."

    def warn(profile: Profile, config: Config) -> tuple[Profile, list[str]]:
        return profile, [warning]

    class IdleServer:
        def serve_forever(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(sarto, "resolve_cvs", warn)
    monkeypatch.setattr(cli, "make_server", lambda *args: IdleServer())
    monkeypatch.setattr(cli, "load_or_create_token", lambda **kwargs: "fake-token")
    result = CliRunner().invoke(cli.app, args)

    assert result.exit_code == 0, result.output
    if json_output:
        assert json.loads(result.stdout)["warnings"] == [warning]
        assert result.stderr == ""
    else:
        assert result.stderr == f"Warning: {warning}\n"
        assert warning not in result.stdout
