import asyncio
import csv
import json
from datetime import date
from pathlib import Path

import pytest

from argospipe.config import FileSourceConfig, Preferences
from argospipe.core.prefilter import prefilter
from argospipe.pipeline import _record
from argospipe.sources.base import RawJob
from argospipe.sources.file_import import FileSource

FIXTURES = Path(__file__).parent / "fixtures" / "file_import"


def test_csv_records_are_loaded_with_source_defaults() -> None:
    source = FileSource(FileSourceConfig(path=FIXTURES / "jobs.csv"))

    jobs = asyncio.run(source.fetch())

    assert len(jobs) == 1
    assert jobs[0].title == "Backend Engineer"
    assert jobs[0].source == "file"
    assert jobs[0].external_id == "https://jobs.example/acme/backend"
    assert source.errors == []


def test_json_records_are_loaded() -> None:
    source = FileSource(FileSourceConfig(path=FIXTURES / "jobs.json"))

    jobs = asyncio.run(source.fetch())

    assert len(jobs) == 1
    assert jobs[0].title == "Data Engineer"
    assert jobs[0].source == "scraper"
    assert jobs[0].external_id == "data-1"
    assert jobs[0].source_name == "Company site"


def test_missing_optional_columns_use_raw_job_defaults() -> None:
    jobs = asyncio.run(FileSource(FileSourceConfig(path=FIXTURES / "minimal.csv")).fetch())

    assert len(jobs) == 1
    assert jobs[0].location is None
    assert jobs[0].description is None
    assert jobs[0].posted_at is None
    assert jobs[0].source_name is None


def test_missing_required_field_skips_row_and_collects_error() -> None:
    source = FileSource(FileSourceConfig(path=FIXTURES / "missing_required.csv"))

    jobs = asyncio.run(source.fetch())

    assert [job.title for job in jobs] == ["Valid role"]
    assert len(source.errors) == 1
    assert "row 2" in source.errors[0]
    assert "company" in source.errors[0]


def test_empty_file_returns_no_jobs() -> None:
    source = FileSource(FileSourceConfig(path=FIXTURES / "empty.csv"))

    jobs = asyncio.run(source.fetch())

    assert jobs == []
    assert source.errors == []


def test_blank_description_sets_missing_description() -> None:
    jobs = asyncio.run(
        FileSource(FileSourceConfig(path=FIXTURES / "blank_description.json")).fetch()
    )

    assert len(jobs) == 1
    assert jobs[0].missing_description is True


def test_unknown_extension_raises_clear_value_error(tmp_path: Path) -> None:
    source = FileSource(FileSourceConfig(path=tmp_path / "jobs.xlsx"))

    try:
        asyncio.run(source.fetch())
    except ValueError as error:
        assert "expected .csv or .json" in str(error)
    else:
        raise AssertionError("unknown extension did not raise ValueError")


def test_csv_without_required_column_skips_every_row(tmp_path: Path) -> None:
    path = tmp_path / "no_company.csv"
    path.write_text("title,url\nBackend Engineer,https://jobs.example/1\n", encoding="utf-8")
    source = FileSource(FileSourceConfig(path=path))

    jobs = asyncio.run(source.fetch())

    assert jobs == []
    assert len(source.errors) == 1
    assert "company" in source.errors[0]


def test_json_object_without_required_key_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "jobs.json"
    path.write_text(
        '[{"title": "A", "company": "Acme", "url": "https://jobs.example/a"},'
        ' {"title": "B", "url": "https://jobs.example/b"}]',
        encoding="utf-8",
    )
    source = FileSource(FileSourceConfig(path=path))

    jobs = asyncio.run(source.fetch())

    assert [job.title for job in jobs] == ["A"]
    assert len(source.errors) == 1
    assert "row 2" in source.errors[0]


def test_blank_signal_columns_are_none_not_a_rejected_row() -> None:
    source = FileSource(FileSourceConfig(path=FIXTURES / "blank_signals.csv"))

    jobs = asyncio.run(source.fetch())

    assert source.errors == []
    assert len(jobs) == 1
    assert jobs[0].applications_count is None
    assert (jobs[0].salary_min, jobs[0].salary_max) == (None, None)
    assert (jobs[0].salary_currency, jobs[0].salary_period) == (None, None)


def _load(tmp_path: Path, extension: str, *dates: str | None) -> tuple[list[RawJob], list[str]]:
    rows: list[dict[str, str]] = []
    for number, posted_at in enumerate(dates, start=1):
        row = {
            "title": f"Role {number}",
            "company": "Acme",
            "url": f"https://jobs.example/{number}",
        }
        if posted_at is not None:
            row["posted_at"] = posted_at
        rows.append(row)
    path = tmp_path / f"dated.{extension}"
    if extension == "json":
        path.write_text(json.dumps(rows), encoding="utf-8")
    else:
        with path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, ["title", "company", "url", "posted_at"])
            writer.writeheader()
            writer.writerows(rows)
    source = FileSource(FileSourceConfig(path=path))
    return asyncio.run(source.fetch()), source.errors


@pytest.mark.parametrize("extension", ["csv", "json"])
@pytest.mark.parametrize("posted_at", ["01/12/2026", "01-12-2026"])
def test_day_first_date_is_filtered_by_age(tmp_path: Path, extension: str, posted_at: str) -> None:
    jobs, errors = _load(tmp_path, extension, posted_at)

    kept, discards = prefilter(
        [_record(jobs[0], "2026-12-30T00:00:00+00:00")],
        Preferences(max_age_days=7),
        today=date(2026, 12, 30),
    )

    assert errors == []
    assert kept == []
    assert discards[0].reasons == ["Posted 29 days ago, older than 7"]


@pytest.mark.parametrize("extension", ["csv", "json"])
@pytest.mark.parametrize(
    ("posted_at", "expected"),
    [
        ("03/04/2026", "2026-04-03"),
        ("2026-12-01", "2026-12-01"),
        ("2026-12-01T10:00:00Z", "2026-12-01T10:00:00Z"),
    ],
)
def test_posted_at_is_stored_as_iso(
    tmp_path: Path, extension: str, posted_at: str, expected: str
) -> None:
    jobs, errors = _load(tmp_path, extension, posted_at)

    assert jobs[0].posted_at == expected
    assert errors == []


@pytest.mark.parametrize("extension", ["csv", "json"])
def test_padded_iso_date_is_read_and_filtered_by_age(tmp_path: Path, extension: str) -> None:
    jobs, errors = _load(tmp_path, extension, " 2020-01-01 ")

    kept, discards = prefilter(
        [_record(jobs[0], "2026-12-30T00:00:00+00:00")],
        Preferences(max_age_days=7),
        today=date(2026, 12, 30),
    )

    days = (date(2026, 12, 30) - date(2020, 1, 1)).days
    assert jobs[0].posted_at == "2020-01-01"
    assert errors == []
    assert kept == []
    assert discards[0].reasons == [f"Posted {days} days ago, older than 7"]


@pytest.mark.parametrize("extension", ["csv", "json"])
@pytest.mark.parametrize("posted_at", ["hace 3 días", "31/02/2026"])
def test_unreadable_date_keeps_the_job_and_warns(
    tmp_path: Path, extension: str, posted_at: str
) -> None:
    jobs, errors = _load(tmp_path, extension, "2026-12-01", posted_at)

    assert [job.posted_at for job in jobs] == ["2026-12-01", None]
    assert len(errors) == 1
    assert "row 2" in errors[0]
    assert posted_at in errors[0]


@pytest.mark.parametrize("extension", ["csv", "json"])
@pytest.mark.parametrize("posted_at", [None, "", "  "])
def test_missing_posted_at_does_not_warn(
    tmp_path: Path, extension: str, posted_at: str | None
) -> None:
    jobs, errors = _load(tmp_path, extension, posted_at)

    assert jobs[0].posted_at is None
    assert errors == []


@pytest.mark.parametrize(("external_id", "expected"), [(12345, "12345"), (0, "0")])
def test_numeric_external_id_is_imported_as_text(
    tmp_path: Path, external_id: int, expected: str
) -> None:
    path = tmp_path / "jobs.json"
    row = {
        "title": "A",
        "company": "Acme",
        "url": "https://jobs.example/a",
        "external_id": external_id,
    }
    path.write_text(json.dumps([row]), encoding="utf-8")
    source = FileSource(FileSourceConfig(path=path))

    jobs = asyncio.run(source.fetch())

    assert [job.external_id for job in jobs] == [expected]
    assert source.errors == []


def test_semicolon_csv_is_imported(tmp_path: Path) -> None:
    path = tmp_path / "jobs.csv"
    path.write_text(
        "title;company;url;location\n"
        "Backend Engineer;Acme;https://jobs.example/1;Buenos Aires, AR\n",
        encoding="utf-8",
    )
    source = FileSource(FileSourceConfig(path=path))

    jobs = asyncio.run(source.fetch())

    assert [(job.title, job.location) for job in jobs] == [("Backend Engineer", "Buenos Aires, AR")]
    assert source.errors == []


def test_invalid_field_is_named_and_counted_once_per_row(tmp_path: Path) -> None:
    path = tmp_path / "jobs.csv"
    path.write_text(
        "title,company,url,salary_min,posted_at\n"
        'A,Acme,https://jobs.example/a,"120,000",yesterday\n'
        "B,Acme,https://jobs.example/b,100,yesterday\n",
        encoding="utf-8",
    )
    source = FileSource(FileSourceConfig(path=path))

    jobs = asyncio.run(source.fetch())
    asyncio.run(source.fetch())

    assert [job.title for job in jobs] == ["B"]
    assert "row 1: invalid salary_min '120,000'" in source.errors
    assert source.discarded_rows == 1
