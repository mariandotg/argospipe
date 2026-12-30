import json
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from argospipe import cli, pipeline, sarto
from argospipe import schedule as scheduler
from argospipe.config import (
    HOME_ENV,
    AtsSourceConfig,
    CandidateProfile,
    Config,
    FileSourceConfig,
    NotionFields,
    NotionSourceConfig,
    Preferences,
    Profile,
    config_path,
    db_path,
    kit_version,
    load_config,
    load_profile,
    profile_path,
    profile_version,
    save_config,
    save_profile,
)
from argospipe.core.models import JobRecord, RunResult
from argospipe.core.schemas import ApplicationKit, MatchResult
from argospipe.db import connect, migrate
from argospipe.db.repo import add_job_source, save_kit, save_match, set_job_status, upsert_job
from argospipe.eval import EvalResult
from argospipe.llm.common import KIT_PROMPT_VERSION, PROMPT_VERSION
from argospipe.llm.provider import Usage
from tests.test_eval import FakeProvider as EvalProvider
from tests.test_eval import write_pairs
from tests.test_profile_import import FakeProvider as ProfileProvider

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


def test_report_json_writes_inbox_without_opening_browser(
    offers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_open(url: str) -> None:
        pytest.fail(f"Browser opened {url}")

    monkeypatch.setattr(webbrowser, "open", unexpected_open)
    result = CliRunner().invoke(cli.app, ["report", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data == {"ok": True, "warnings": [], "report_path": data["report_path"], "count": 2}
    assert Path(data["report_path"]).is_file()


def test_run_json_validates_with_failed_source(tmp_path: Path) -> None:
    save_config(Config(sources=[FileSourceConfig(path=tmp_path / "missing-jobs.json")]))
    result = _invoke("run", "--dry-run", "--json")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["warnings"] == []
    assert Path(data["report_path"]).is_file()
    (source,) = RunResult.model_validate_json(result.stdout).sources
    assert source.ok is False


def test_run_json_rejects_notion_writeback() -> None:
    profile_path().unlink()
    result = _invoke("run", "--dry-run", "--json", "--notion-writeback")

    assert result.returncode == 2
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert data["errors"][0]["field"] == "--notion-writeback"


@pytest.mark.parametrize("command", ["run", "report"])
@pytest.mark.parametrize("missing", [profile_path, config_path])
def test_json_missing_setup(command: str, missing: Callable[[], Path]) -> None:
    missing().unlink()
    result = _invoke(command, "--json")

    assert result.returncode == 1
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert data["errors"][0]["file"] == str(missing())


@pytest.mark.parametrize("command", [["run"], ["profile", "import", "cv.txt", "--force"]])
def test_json_missing_api_key(command: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret")
    monkeypatch.setattr(cli, "get_api_key", lambda *_: None)
    result = CliRunner().invoke(cli.app, [*command, "--json"])

    assert result.exit_code == 1
    assert result.stderr == ""
    assert "fake-secret" not in result.stdout
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert "OPENAI_API_KEY" in data["errors"][0]["message"]


def test_mark_and_stats_json(offers: None) -> None:
    result = _invoke("mark", SECOND[:8], "APPLIED", "--note", "Sent", "--json")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "ok": True,
        "warnings": [],
        "id": SECOND,
        "status": "applied",
        "note": "Sent",
    }

    result = _invoke("stats", "--json")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "ok": True,
        "warnings": [],
        "runs": 0,
        "matching_cost_usd": 0,
        "kit_cost_usd": 0,
        "fill_cost_usd": 0,
        "applied": 2,
        "interviews": 1,
        "discarded": 1,
        "minutes_per_application_median": 12.5,
        "applications_timed": 1,
    }


@pytest.mark.parametrize("job_id, message", [("ffff", "No job"), ("abcd", "ambiguous")])
def test_mark_json_id_errors(offers: None, job_id: str, message: str) -> None:
    result = _invoke("mark", job_id, "applied", "--json")

    assert result.returncode == 1
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    (error,) = data["errors"]
    assert error["field"] == "job_id"
    assert message in error["message"]


ATS_URL = "https://jobs.lever.co/example-company"


def test_sources_json_round_trip_without_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTION_TOKEN", "fake-notion-secret")
    notion = NotionSourceConfig(
        database_id="example-id",
        fields=NotionFields(
            title="Title",
            company="Company",
            location="Location",
            url="URL",
            description="Description",
        ),
    )
    save_config(Config(sources=[notion]))
    added = _invoke("sources", "add", ATS_URL, "--name", "Example Company", "--json")
    listed = _invoke("sources", "list", "--json")

    assert added.returncode == listed.returncode == 0
    assert added.stderr == listed.stderr == ""
    assert "fake-notion-secret" not in listed.stdout
    source = {"type": "ats", "ats": "lever", "slug": "example-company", "name": "Example Company"}
    assert json.loads(added.stdout) == {"ok": True, "warnings": [], "source": source}
    assert json.loads(listed.stdout) == {
        "ok": True,
        "warnings": [],
        "sources": [notion.model_dump(mode="json"), source],
    }


@pytest.mark.parametrize(
    "url, message",
    [(ATS_URL, "already configured"), ("https://example.com/careers", "Unsupported careers URL")],
)
def test_sources_add_json_errors(url: str, message: str) -> None:
    save_config(Config(sources=[AtsSourceConfig(ats="lever", slug="example-company")]))
    result = _invoke("sources", "add", url, "--json")

    assert result.returncode == 1
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert message in data["errors"][0]["message"]


def test_eval_json_still_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pairs = tmp_path / "pairs.yaml"
    write_pairs(pairs)
    api_key = "fake-eval-secret"
    provider = EvalProvider({"a": 90, "b": 40})
    match = provider.match

    async def failing_match(
        profile: CandidateProfile, preferences: Preferences, job: JobRecord
    ) -> tuple[MatchResult, Usage]:
        if job.title == "b":
            raise RuntimeError(f"Invalid API key {api_key}")
        return await match(profile, preferences, job)

    monkeypatch.setattr(cli, "get_api_key", lambda *_: api_key)
    monkeypatch.setattr(provider, "match", failing_match)
    monkeypatch.setattr(cli, "make_provider", lambda _: provider)
    result = CliRunner().invoke(
        cli.app, ["eval", "--pairs", str(pairs), "--model", load_config().model, "--json"]
    )

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["warnings"] == []
    assert api_key not in result.stdout
    evaluation = EvalResult.model_validate_json(result.stdout)
    assert evaluation.pairs == 2
    assert evaluation.models[0].rows[1].error == "RuntimeError: Invalid API key [redacted]"


def test_eval_json_missing_pairs(tmp_path: Path) -> None:
    pairs = str(tmp_path / "absent.yaml")
    result = _invoke("eval", "--model", load_config().model, "--pairs", pairs, "--json")

    assert result.returncode == 1
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert data["errors"][0]["file"] == pairs


@pytest.mark.parametrize("json_first", [True, False])
def test_eval_sample_json(offers: None, tmp_path: Path, json_first: bool) -> None:
    out = tmp_path / "pairs.yaml"
    args = ("--json", "sample") if json_first else ("sample", "--json")
    result = _invoke("eval", *args, "--n", "2", "--out", str(out))

    assert result.returncode == 0, result.stdout
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "ok": True,
        "warnings": [],
        "pairs": 2,
        "out": str(out),
    }
    assert out.is_file()


def test_eval_sample_json_missing_database() -> None:
    result = _invoke("eval", "sample", "--json")

    assert result.returncode == 1
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert data["errors"][0]["file"] == str(db_path())


def test_schedule_json_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plist = tmp_path / "example.plist"

    def install(executable: object, hour: int, minute: int, log_dir: Path) -> Path:
        assert (hour, minute, log_dir) == (7, 30, tmp_path)
        return plist

    monkeypatch.setattr(scheduler, "current_platform", lambda: "darwin")
    monkeypatch.setattr(scheduler, "install_macos", install)
    result = CliRunner().invoke(cli.app, ["schedule", "--at", "7:30", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "ok": True,
        "warnings": [],
        "action": "install",
        "platform": "darwin",
        "at": "07:30",
        "detail": f"Installed launchd agent {scheduler.LABEL} at {plist}.",
        "log_file": str(tmp_path / "schedule.log"),
    }


@pytest.mark.parametrize(
    "platform, args, action, at, detail",
    [
        ("linux", ["--remove"], "remove", None, "No schedule installed."),
        ("win32", [], "instructions", "09:00", "Task Scheduler"),
    ],
)
def test_schedule_json_without_install(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    args: list[str],
    action: str,
    at: str | None,
    detail: str,
) -> None:
    monkeypatch.setattr(scheduler, "current_platform", lambda: platform)
    monkeypatch.setattr(scheduler, "remove_linux", lambda: False)
    result = CliRunner().invoke(cli.app, ["schedule", *args, "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["warnings"] == []
    assert (data["action"], data["platform"], data["at"]) == (action, platform, at)
    assert detail in data["detail"]
    assert data["log_file"] is None


def test_schedule_json_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> Path:
        raise RuntimeError("test scheduler failure")

    monkeypatch.setattr(scheduler, "current_platform", lambda: "darwin")
    monkeypatch.setattr(scheduler, "install_macos", fail)
    result = CliRunner().invoke(cli.app, ["schedule", "--json"])

    assert result.exit_code == 1
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert "test scheduler failure" in data["errors"][0]["message"]


def test_profile_import_json_writes_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = tmp_path / "cv.txt"
    cv.write_text(CV_CONTENT, encoding="utf-8")
    provider = ProfileProvider()
    monkeypatch.setattr(cli, "get_api_key", lambda *_: "fake-key")
    monkeypatch.setattr(cli, "make_provider", lambda _: provider)
    result = CliRunner().invoke(cli.app, ["profile", "import", str(cv), "--force", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert provider.calls == [CV_CONTENT]
    assert CV_CONTENT not in result.stdout
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert "no position dates" in data["warnings"][0]
    assert data["profile_path"] == str(profile_path())
    assert data["profile"] == load_profile().profile.model_dump(mode="json")
    assert data["usage"] == {
        "tokens_in": 100,
        "tokens_out": 20,
        "cost_usd": pytest.approx(0.00002),
    }


def test_schedule_json_rejects_invalid_time(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_scheduler_call() -> str:
        pytest.fail("The scheduler was called with an invalid time")

    monkeypatch.setattr(scheduler, "current_platform", unexpected_scheduler_call)
    result = CliRunner().invoke(cli.app, ["schedule", "--at", "25:00", "--json"])

    assert result.exit_code == 1
    assert result.stderr == ""
    assert json.loads(result.stdout)["errors"][0]["field"] == "at"


def test_unexpected_json_failure_uses_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fail(*args: object, **kwargs: object) -> RunResult:
        raise RuntimeError("Unexpected provider failure with fake-secret")

    monkeypatch.setattr(pipeline, "run", fail)
    monkeypatch.setattr(sys, "argv", ["argospipe", "run", "--dry-run", "--json"])

    assert cli.entrypoint() == 1
    stdout, stderr = capsys.readouterr()
    assert stderr == ""
    assert "fake-secret" not in stdout
    data = json.loads(stdout)
    assert data["ok"] is False
    assert data["errors"][0]["message"]
