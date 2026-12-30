import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from argospipe.core.models import JobRecord
from argospipe.core.schemas import MatchResult
from argospipe.db import connect, migrate
from argospipe.db.repo import (
    JobIdError,
    add_job_source,
    close_stale_jobs,
    finish_run,
    get_cached_match,
    job_statuses,
    open_jobs_without_match,
    record_run_job,
    resolve_job_id,
    save_match,
    set_job_status,
    start_run,
    strong_matches_without_kit,
    upsert_job,
)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = connect(tmp_path / "argospipe.db")
    migrate(db)
    yield db
    db.close()


def _job(fingerprint: str = "job-1", **changes: object) -> JobRecord:
    values: dict[str, object] = {
        "fingerprint": fingerprint,
        "company": "Acme",
        "title": "Engineer",
        "description": "Build APIs",
        "text_hash": "hash-1",
        "stack": ["python", "sqlite"],
        "first_seen": "ignored",
        "last_seen": "ignored",
    }
    values.update(changes)
    return JobRecord.model_validate(values)


def _result() -> MatchResult:
    return MatchResult(score=85, seniority_match="match", remote_eligible="yes", summary="Good fit")


def test_upsert_keeps_first_seen_and_updates_mutable_fields(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job(), "2026-10-01")
    upsert_job(conn, _job(), "2026-10-01")
    upsert_job(
        conn,
        _job(description="Build data services", text_hash="hash-2", stack=["python"]),
        "2026-10-02",
    )

    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    assert row["first_seen"] == "2026-10-01"
    assert row["last_seen"] == "2026-10-02"
    assert row["description"] == "Build data services"
    assert row["text_hash"] == "hash-2"
    assert json.loads(row["stack"]) == ["python"]


def test_source_run_and_stale_job_persistence(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job(), "2026-10-01")
    add_job_source(conn, "job-1", "csv", "external-1", "https://example.com/1")
    add_job_source(conn, "job-1", "csv", "external-1", "https://example.com/1")
    assert conn.execute("SELECT COUNT(*) FROM job_sources").fetchone()[0] == 1

    run_id = start_run(conn, "2026-10-02")
    record_run_job(conn, run_id, "job-1", "prefiltered_out", ["wrong location"])
    finish_run(conn, run_id, "2026-10-03", "completed", {"discarded": 1}, 10, 2, 0.01, 0.0)
    run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert run["status"] == "completed"
    assert json.loads(run["stats"]) == {"discarded": 1}
    assert (run["tokens_in"], run["tokens_out"], run["cost_usd"]) == (10, 2, 0.01)
    assert json.loads(conn.execute("SELECT reasons FROM run_jobs").fetchone()[0]) == [
        "wrong location"
    ]
    assert close_stale_jobs(conn, "2026-10-02") == 1
    assert close_stale_jobs(conn, "2026-10-02") == 0


def test_match_cache_requires_every_key_part(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job(), "2026-10-01")
    upsert_job(conn, _job("job-2"), "2026-10-01")
    key = ("job-1", "hash-1", "profile-1", "prompt-1", "model-1", "anthropic")
    save_match(conn, *key, _result(), 100, 20, "2026-10-01")
    save_match(conn, *key, _result(), 200, 40, "2026-10-02")

    assert get_cached_match(conn, *key) == _result()
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 1
    for index, changed in enumerate(
        ("job-2", "hash-2", "profile-2", "prompt-2", "model-2", "openai")
    ):
        candidate = list(key)
        candidate[index] = changed
        assert get_cached_match(conn, *candidate) is None


def test_match_cache_distinguishes_provider_with_same_model(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job(), "2026-10-01")
    anthropic_key = ("job-1", "hash-1", "profile-1", "prompt-1", "shared-model", "anthropic")
    openai_key = ("job-1", "hash-1", "profile-1", "prompt-1", "shared-model", "openai")
    save_match(conn, *anthropic_key, _result(), 1, 1, "2026-10-01")
    save_match(
        conn,
        *openai_key,
        MatchResult(
            score=42, seniority_match="below", remote_eligible="yes", summary="Other provider"
        ),
        2,
        2,
        "2026-10-01",
    )

    assert get_cached_match(conn, *anthropic_key) == _result()
    openai_cached = get_cached_match(conn, *openai_key)
    assert openai_cached is not None
    assert openai_cached.score == 42


def test_open_jobs_without_match_excludes_matched_and_closed(conn: sqlite3.Connection) -> None:
    for fingerprint in ("matched", "new", "closed", "changed"):
        upsert_job(conn, _job(fingerprint), "2026-10-01")
    upsert_job(conn, _job("closed", status="closed"), "2026-10-01")
    save_match(
        conn,
        "matched",
        "hash-1",
        "profile",
        "prompt",
        "model",
        "anthropic",
        _result(),
        1,
        1,
        "now",
    )
    save_match(
        conn,
        "changed",
        "old-hash",
        "profile",
        "prompt",
        "model",
        "anthropic",
        _result(),
        1,
        1,
        "now",
    )

    jobs = open_jobs_without_match(conn, "profile", "prompt", "model", "anthropic")
    assert [job.fingerprint for job in jobs] == ["changed", "new"]
    assert jobs[0].stack == ["python", "sqlite"]
    other_jobs = open_jobs_without_match(conn, "other", "prompt", "model", "anthropic")
    assert [job.fingerprint for job in other_jobs] == [
        "changed",
        "matched",
        "new",
    ]


def test_seen_again_reopens_closed_job(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job(), "2026-09-01")
    assert close_stale_jobs(conn, "2026-09-20") == 1

    upsert_job(conn, _job(), "2026-10-01")

    row = conn.execute("SELECT status, last_seen FROM jobs").fetchone()
    assert (row["status"], row["last_seen"]) == ("open", "2026-10-01")


def test_posted_at_persists_and_is_not_erased_by_an_undated_update(
    conn: sqlite3.Connection,
) -> None:
    upsert_job(conn, _job(posted_at="2026-12-08"), "2026-12-09")
    upsert_job(conn, _job(), "2026-12-10")

    [job] = open_jobs_without_match(conn, "profile", "prompt", "model", "anthropic")
    assert job.posted_at == "2026-12-08"


def test_strong_matches_without_kit_filters_by_eligibility(conn: sqlite3.Connection) -> None:
    for verdict in ("yes", "unclear", "no"):
        upsert_job(conn, _job(f"job-{verdict}"), "2026-10-01")
        result = _result().model_copy(update={"remote_eligible": verdict})
        save_match(
            conn, f"job-{verdict}", "hash-1", "pv1", "match_v2", "m", "p", result, 1, 1, "now"
        )
    upsert_job(conn, _job("job-missing"), "2026-10-01")
    legacy = _result().model_dump(exclude={"remote_eligible"})
    conn.execute(
        """
        INSERT INTO matches (fingerprint, text_hash, profile_version, prompt_version, model,
            provider, score, result, created_at)
        VALUES ('job-missing', 'hash-1', 'pv1', 'match_v2', 'm', 'p', 85, ?, 'now')
        """,
        (json.dumps(legacy),),
    )

    found = strong_matches_without_kit(conn, "pv1", "match_v2", "m", "p", "kit_v1", 80, "kv1")

    assert [(job.fingerprint, match.remote_eligible) for job, match in found] == [
        ("job-unclear", "unclear"),
        ("job-yes", "yes"),
    ]


def test_strong_matches_without_kit_skips_applied_and_discarded(conn: sqlite3.Connection) -> None:
    for name in ("job-applied", "job-discarded", "job-interview", "job-none"):
        upsert_job(conn, _job(name), "2026-10-01")
        save_match(conn, name, "hash-1", "pv1", "match_v2", "m", "p", _result(), 1, 1, "now")
    for name, status in (
        ("job-applied", "applied"),
        ("job-discarded", "discarded"),
        ("job-interview", "interview"),
    ):
        set_job_status(conn, name, status, None, "2026-10-02")

    found = strong_matches_without_kit(conn, "pv1", "match_v2", "m", "p", "kit_v1", 80, "kv1")

    assert [job.fingerprint for job, _ in found] == ["job-interview", "job-none"]


def test_open_jobs_without_match_skips_discarded_only(conn: sqlite3.Connection) -> None:
    for name in ("job-applied", "job-discarded", "job-interview", "job-none"):
        upsert_job(conn, _job(name), "2026-10-01")
    for name, status in (
        ("job-applied", "applied"),
        ("job-discarded", "discarded"),
        ("job-interview", "interview"),
    ):
        set_job_status(conn, name, status, None, "2026-10-02")

    found = open_jobs_without_match(conn, "pv2", "match_v2", "m", "p")

    assert [job.fingerprint for job in found] == ["job-applied", "job-interview", "job-none"]


def test_resolve_job_id_accepts_unique_prefix(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job("abcd1234ef"), "2026-10-01")
    upsert_job(conn, _job("abff5678ef"), "2026-10-01")
    assert resolve_job_id(conn, "abcd") == "abcd1234ef"


def test_resolve_job_id_rejects_ambiguous_and_unknown(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job("abcd1234ef"), "2026-10-01")
    upsert_job(conn, _job("abff5678ef"), "2026-10-01")
    with pytest.raises(JobIdError, match="ambiguous"):
        resolve_job_id(conn, "ab")
    with pytest.raises(JobIdError, match="No job"):
        resolve_job_id(conn, "zz")
    with pytest.raises(JobIdError):
        resolve_job_id(conn, "%")


def test_set_job_status_overwrites_previous_status(conn: sqlite3.Connection) -> None:
    upsert_job(conn, _job("abcd1234ef"), "2026-10-01")
    set_job_status(conn, "abcd1234ef", "applied", None, "2026-10-02")
    set_job_status(conn, "abcd1234ef", "interview", "call Tue", "2026-10-03")
    assert job_statuses(conn) == {"abcd1234ef": "interview"}


def test_saturation_and_salary_fields_persist_and_are_not_erased(
    conn: sqlite3.Connection,
) -> None:
    upsert_job(
        conn,
        _job(
            applications_count=630,
            salary_min=1500,
            salary_max=2500,
            salary_currency="USD",
            salary_period="month",
        ),
        "2026-12-09",
    )
    upsert_job(conn, _job(), "2026-12-10")
    upsert_job(conn, _job(applications_count=700), "2026-12-11")

    [job] = open_jobs_without_match(conn, "profile", "prompt", "model", "anthropic")
    assert job.applications_count == 700
    assert (job.salary_min, job.salary_max) == (1500, 2500)
    assert (job.salary_currency, job.salary_period) == ("USD", "month")


@pytest.mark.parametrize("empty", [None, "", "  \n"], ids=["none", "empty", "blank"])
def test_empty_text_fields_do_not_erase_stored_values(
    conn: sqlite3.Connection, empty: str | None
) -> None:
    stored: dict[str, object] = {
        "description": "Build APIs",
        "text_hash": "hash-1",
        "location": "Argentina",
        "lang": "en",
        "url": "https://example.com/a",
    }
    upsert_job(conn, _job("job-1", modality="remote", seniority="senior", **stored), "2026-10-01")
    update = dict.fromkeys(stored, empty)
    upsert_job(conn, _job("job-1", stack=[], **update), "2026-10-02")

    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert {name: row[name] for name in stored} == stored
    assert (row["modality"], row["seniority"]) == ("remote", "senior")
    assert json.loads(row["stack"]) == ["python", "sqlite"]


def test_new_description_replaces_the_fields_derived_from_the_old_one(
    conn: sqlite3.Connection,
) -> None:
    upsert_job(conn, _job(modality="hybrid", seniority="senior", lang="en"), "2026-10-01")
    upsert_job(conn, _job(description="Build data services", stack=[]), "2026-10-02")

    row = conn.execute("SELECT modality, seniority, stack, lang FROM jobs").fetchone()
    assert tuple(row) == (None, None, "[]", None)
