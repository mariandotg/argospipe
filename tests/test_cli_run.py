import json
import re
import webbrowser
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from argospipe import config, pipeline
from argospipe.cli import app
from argospipe.config import Config, NotionFields, NotionSourceConfig
from argospipe.core.models import RunResult
from argospipe.db import connect
from argospipe.output.notion import NotionWritebackError, WritebackReport
from argospipe.sources.base import RawJob
from tests.test_pipeline import JOBS, PROFILE, FakeProvider, raw

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    return tmp_path


def configure(home: Path) -> None:
    jobs_file = home / "jobs.json"
    jobs_file.write_text(
        json.dumps([job.model_dump(exclude={"missing_description"}) for job in JOBS])
    )
    config.save_config(config.Config(sources=[config.FileSourceConfig(path=jobs_file)]))
    config.save_profile(PROFILE)


def test_run_without_profile_suggests_profile_import(home: Path) -> None:
    result = runner.invoke(app, ["run"])

    assert result.exit_code == 1
    assert "argospipe profile import" in result.output


def test_run_without_config_suggests_sources_add(home: Path) -> None:
    config.save_profile(PROFILE)

    result = runner.invoke(app, ["run"])

    assert result.exit_code == 1
    assert "argospipe sources add" in result.output


def test_run_json_with_max_matches_override(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(home)
    provider = FakeProvider()
    monkeypatch.setattr(pipeline, "make_provider", lambda config: provider)

    result = runner.invoke(app, ["run", "--json", "--max-matches", "1", "--no-open"])

    assert result.exit_code == 0, result.output
    run_result = RunResult.model_validate_json(result.output)
    assert run_result.matched_count == 1
    assert len(provider.calls) == 1
    assert run_result.sources[0].fetched == 5


def test_run_prints_summary(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())

    result = runner.invoke(app, ["run", "--notion-writeback", "--no-open"])

    assert result.exit_code == 0, result.output
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "Matched: 2" in output
    assert "Recommended" in output
    assert "Acme fits." in output


def test_dry_run_needs_no_api_key(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(home)
    monkeypatch.delenv("OPENAI_API_KEY")

    def no_provider(config: Config) -> None:
        raise AssertionError("dry run must not build a provider")

    monkeypatch.setattr(pipeline, "make_provider", no_provider)

    result = runner.invoke(app, ["run", "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    run_result = RunResult.model_validate_json(result.output)
    assert run_result.matches == []
    assert run_result.new_count == 5


def test_run_writes_report_and_opens_browser(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    opened: list[str] = []

    def open_report(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", open_report)

    result = runner.invoke(app, ["run"])

    assert result.exit_code == 0, result.output
    reports = list((home / "reports").glob("*.html"))
    assert len(reports) == 1
    assert re.fullmatch(r"\d{8}-\d{6}Z\.html", reports[0].name)
    assert reports[0].read_text(encoding="utf-8")
    assert opened == [reports[0].as_uri()]


def test_run_no_open_skips_browser(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    monkeypatch.setattr(webbrowser, "open", lambda url: (_ for _ in ()).throw(AssertionError(url)))

    result = runner.invoke(app, ["run", "--no-open"])

    assert result.exit_code == 0, result.output
    assert list((home / "reports").glob("*.html"))


def test_run_json_writes_a_report_without_opening_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    monkeypatch.setattr(webbrowser, "open", lambda url: (_ for _ in ()).throw(AssertionError(url)))

    result = runner.invoke(app, ["run", "--json"])

    assert result.exit_code == 0, result.output
    RunResult.model_validate_json(result.output)
    assert len(list((home / "reports").glob("*.html"))) == 1


def _report_html(home: Path, *args: str) -> str:
    for old in (home / "reports").glob("*.html"):
        old.unlink()
    result = runner.invoke(app, [*args, "--no-open"])
    assert result.exit_code == 0, result.output
    (report,) = (home / "reports").glob("*.html")
    return report.read_text(encoding="utf-8")


def test_second_run_keeps_earlier_matches_in_the_report(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    first = _report_html(home, "run")
    second = _report_html(home, "run")

    assert first.count(">nuevo<") == 2
    assert second.count('class="card"') == 2
    assert ">nuevo<" not in second


def test_report_builds_the_inbox_without_sources_or_llm(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    from_run = _report_html(home, "run")

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("report must not use sources or the LLM")

    monkeypatch.setattr(pipeline, "make_provider", forbidden)
    monkeypatch.setattr(pipeline, "run", forbidden)
    monkeypatch.delenv("OPENAI_API_KEY")

    html = _report_html(home, "report")

    assert "argospipe run #1" in html
    assert html.count('class="card"') == from_run.count('class="card"') == 2
    assert html.count(">nuevo<") == 2
    assert "Company Evil Corp is excluded" in html

    conn = connect(config.db_path())
    (fingerprint,) = conn.execute("SELECT fingerprint FROM matches LIMIT 1").fetchone()
    conn.close()
    assert runner.invoke(app, ["mark", fingerprint, "applied"]).exit_code == 0

    assert _report_html(home, "report").count('class="card"') == 1
    assert _report_html(home, "report", "--all").count('class="card"') == 2


def test_report_without_any_run_opens_an_empty_inbox(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", opened.append)

    result = runner.invoke(app, ["report"])

    assert result.exit_code == 0, result.output
    (report,) = (home / "reports").glob("*.html")
    assert "No offers met the threshold." in report.read_text(encoding="utf-8")
    assert opened == [report.as_uri()]


def test_notion_writeback_only_with_flag_and_sources(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    calls: list[str] = []

    async def fake_writeback(
        result: RunResult,
        notion_config: NotionSourceConfig,
        *,
        threshold: int,
        token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> WritebackReport:
        calls.append(notion_config.database_id)
        return WritebackReport()

    monkeypatch.setattr("argospipe.cli.writeback", fake_writeback)

    without = runner.invoke(app, ["run", "--no-open"])
    assert without.exit_code == 0
    assert calls == []

    notion = NotionSourceConfig(
        database_id="db-test",
        fields=NotionFields(
            title="Name", company="Co", location="Geo", url="Link", description="Desc"
        ),
    )
    cfg = config.load_config()
    config.save_config(cfg.model_copy(update={"sources": [*cfg.sources, notion]}))

    with_flag = runner.invoke(app, ["run", "--no-open", "--notion-writeback"])
    assert with_flag.exit_code == 0, with_flag.output
    assert calls == ["db-test"]


def test_notion_writeback_skipped_on_dry_run(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(home)
    monkeypatch.delenv("OPENAI_API_KEY")
    notion = NotionSourceConfig(
        database_id="db-dry",
        fields=NotionFields(
            title="Name", company="Co", location="Geo", url="Link", description="Desc"
        ),
    )
    cfg = config.load_config()
    config.save_config(cfg.model_copy(update={"sources": [*cfg.sources, notion]}))
    calls: list[str] = []

    async def fake_writeback(
        _result: RunResult,
        notion_config: NotionSourceConfig,
        *,
        threshold: int,
        token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> WritebackReport:
        calls.append(notion_config.database_id)
        return WritebackReport()

    monkeypatch.setattr("argospipe.cli.writeback", fake_writeback)

    result = runner.invoke(app, ["run", "--dry-run", "--notion-writeback", "--no-open"])

    assert result.exit_code == 0
    assert calls == []
    assert "skipped on dry runs" in result.output


def test_notion_writeback_warns_without_notion_source(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())

    result = runner.invoke(app, ["run", "--no-open", "--notion-writeback"])

    assert result.exit_code == 0, result.output
    assert "no Notion sources are configured" in result.output


def test_notion_writeback_page_errors_still_exit_zero(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    notion = NotionSourceConfig(
        database_id="db-pages",
        fields=NotionFields(
            title="Name", company="Co", location="Geo", url="Link", description="Desc"
        ),
    )
    cfg = config.load_config()
    config.save_config(cfg.model_copy(update={"sources": [*cfg.sources, notion]}))

    async def failing_pages(
        _result: RunResult,
        _notion_config: NotionSourceConfig,
        *,
        threshold: int,
        token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> WritebackReport:
        return WritebackReport(errors=["page abc: connection reset"])

    monkeypatch.setattr("argospipe.cli.writeback", failing_pages)

    result = runner.invoke(app, ["run", "--no-open", "--notion-writeback"])

    assert result.exit_code == 0, result.output
    assert "page abc: connection reset" in result.output
    assert "errors 1" in result.output


def test_notion_writeback_missing_token_exits_one(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    notion = NotionSourceConfig(
        database_id="db-token",
        fields=NotionFields(
            title="Name", company="Co", location="Geo", url="Link", description="Desc"
        ),
    )
    cfg = config.load_config()
    config.save_config(cfg.model_copy(update={"sources": [*cfg.sources, notion]}))

    result = runner.invoke(app, ["run", "--no-open", "--notion-writeback"])

    assert result.exit_code == 1, result.output
    assert "Notion writeback failed:" in result.output
    assert "NOTION_TOKEN" in result.output
    assert "Traceback" not in result.output


def test_notion_writeback_schema_error_exits_one(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home)
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())
    notion = NotionSourceConfig(
        database_id="db-bad",
        fields=NotionFields(
            title="Name", company="Co", location="Geo", url="Link", description="Desc"
        ),
    )
    cfg = config.load_config()
    config.save_config(cfg.model_copy(update={"sources": [*cfg.sources, notion]}))

    async def schema_error(
        _result: RunResult,
        _notion_config: NotionSourceConfig,
        *,
        threshold: int,
        token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> WritebackReport:
        raise NotionWritebackError("schema mismatch")

    monkeypatch.setattr("argospipe.cli.writeback", schema_error)

    result = runner.invoke(app, ["run", "--no-open", "--notion-writeback"])

    assert result.exit_code == 1
    assert "schema mismatch" in result.output


def configure_csv(home: Path, content: str) -> None:
    jobs_file = home / "jobs.csv"
    jobs_file.write_text(content, encoding="utf-8")
    config.save_config(config.Config(sources=[config.FileSourceConfig(path=jobs_file)]))
    config.save_profile(PROFILE)


def configure_jobs(home: Path, jobs: list[RawJob]) -> None:
    jobs_file = home / "jobs.json"
    jobs_file.write_text(
        json.dumps([job.model_dump(exclude={"missing_description"}) for job in jobs])
    )
    config.save_config(config.Config(sources=[config.FileSourceConfig(path=jobs_file)]))
    config.save_profile(PROFILE)


BAD_SALARY_CSV = 'title,company,url,salary_min\nBackend,Acme,https://jobs.example/1,"120,000"\n'


def test_run_warns_about_discarded_file_rows(home: Path) -> None:
    configure_csv(home, BAD_SALARY_CSV)

    result = runner.invoke(app, ["run", "--dry-run", "--no-open"])

    assert result.exit_code == 0, result.output
    output = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", result.output).split())
    assert "Warning: file: row 1: invalid salary_min '120,000'" in output


def test_run_json_counts_discarded_file_rows(home: Path) -> None:
    configure_csv(home, BAD_SALARY_CSV)

    result = runner.invoke(app, ["run", "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["sources"][0]["discarded_rows"] == 1


def test_run_without_bad_rows_shows_no_warnings(home: Path) -> None:
    configure_csv(home, "title,company,url\nBackend,Acme,https://jobs.example/1\n")

    result = runner.invoke(app, ["run", "--dry-run", "--no-open"])

    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output


def test_run_table_prints_brackets_in_titles_and_companies(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_jobs(
        home,
        [
            raw("Senior Backend Engineer [/x]", "Acme [/x]"),
            raw("Senior Backend Engineer [m/f/d]", "Globex [dev]"),
        ],
    )
    monkeypatch.setattr(pipeline, "make_provider", lambda config: FakeProvider())

    result = runner.invoke(app, ["run", "--no-open"])

    assert result.exit_code == 0, result.output
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "Senior Backend Engineer [/x]" in output
    assert "Senior Backend Engineer [m/f/d]" in output
    assert "Acme [/x]" in output
    assert "Globex [dev]" in output
