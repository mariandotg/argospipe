import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Literal

import pytest

from argospipe.core.models import JobRecord, RunMatch
from argospipe.core.schemas import ApplicationKit, MatchResult
from argospipe.db import connect, migrate
from argospipe.db.repo import (
    inbox_matches,
    latest_open_matches,
    save_kit,
    save_match,
    set_job_status,
    upsert_job,
)

TODAY = date(2026, 10, 20)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = connect(tmp_path / "argospipe.db")
    migrate(db)
    yield db
    db.close()


def _add(
    conn: sqlite3.Connection,
    fingerprint: str,
    score: int = 80,
    *,
    posted_at: str | None = None,
    first_seen: str = "2026-10-19T10:00:00+00:00",
    status: str = "open",
    remote_eligible: Literal["yes", "no", "unclear"] = "yes",
    created_at: str = "2026-10-19",
    prompt_version: str = "prompt",
    text_hash: str = "hash",
) -> None:
    job = JobRecord.model_validate(
        {
            "fingerprint": fingerprint,
            "company": "Acme",
            "title": fingerprint,
            "description": "d",
            "text_hash": text_hash,
            "posted_at": posted_at,
            "status": status,
            "first_seen": "x",
            "last_seen": "x",
        }
    )
    upsert_job(conn, job, first_seen)
    result = MatchResult(
        score=score, seniority_match="match", remote_eligible=remote_eligible, summary="s"
    )
    save_match(
        conn,
        fingerprint,
        text_hash,
        "profile",
        prompt_version,
        "model",
        "openai",
        result,
        0,
        0,
        created_at,
    )


def _inbox(
    conn: sqlite3.Connection, *, max_age_days: int | None = 7, show_all: bool = False
) -> list[RunMatch]:
    latest = latest_open_matches(
        conn, "profile", "prompt", "model", "openai", "kit-profile", "kit-prompt"
    )
    return inbox_matches(
        conn,
        latest,
        threshold=70,
        max_age_days=max_age_days,
        today=TODAY,
        show_all=show_all,
    )


def _ids(matches: list[RunMatch]) -> list[str]:
    return [m.job.fingerprint for m in matches]


def test_inbox_drops_closed_below_threshold_ineligible_and_other_versions(
    conn: sqlite3.Connection,
) -> None:
    _add(conn, "keep", 70)
    _add(conn, "closed", status="closed")
    _add(conn, "low", 69)
    _add(conn, "abroad", remote_eligible="no")
    _add(conn, "unclear", 75, remote_eligible="unclear")
    _add(conn, "old-prompt", prompt_version="previous")

    assert _ids(_inbox(conn)) == ["unclear", "keep"]


def test_inbox_age_uses_posted_at_else_first_seen(conn: sqlite3.Connection) -> None:
    _add(conn, "old-posted", posted_at="2026-10-01")
    _add(conn, "old-seen", first_seen="2026-10-01T10:00:00+00:00")
    _add(conn, "recent-posted", posted_at="2026-10-13", first_seen="2026-10-01")
    _add(conn, "bad-posted", posted_at="yesterday", first_seen="2026-10-01")

    assert _ids(_inbox(conn)) == ["recent-posted"]
    assert len(_inbox(conn, max_age_days=None)) == 4


def test_inbox_hides_applied_and_discarded_unless_all(conn: sqlite3.Connection) -> None:
    for fingerprint, status in (("a", "applied"), ("d", "discarded"), ("i", "interview")):
        _add(conn, fingerprint)
        set_job_status(conn, fingerprint, status, None, "2026-10-19")

    assert _ids(_inbox(conn)) == ["i"]
    assert sorted(_ids(_inbox(conn, show_all=True))) == ["a", "d", "i"]


def test_inbox_latest_match_wins(conn: sqlite3.Connection) -> None:
    _add(conn, "dropped", 90, created_at="2026-10-18", text_hash="v1")
    _add(conn, "dropped", 40, created_at="2026-10-19", text_hash="v2")
    _add(conn, "raised", 40, created_at="2026-10-18", text_hash="v1")
    _add(conn, "raised", 90, created_at="2026-10-19", text_hash="v2")

    matches = _inbox(conn)

    assert _ids(matches) == ["raised"]
    assert matches[0].result.score == 90


def test_inbox_sorts_by_score_then_newest(conn: sqlite3.Connection) -> None:
    _add(conn, "a-older", 80, posted_at="2026-10-15")
    _add(conn, "b-newer", 80, first_seen="2026-10-18T10:00:00+00:00")
    _add(conn, "c-best", 95, posted_at="2026-10-14")

    assert _ids(_inbox(conn)) == ["c-best", "b-newer", "a-older"]


def test_inbox_includes_the_cached_kit(conn: sqlite3.Connection) -> None:
    _add(conn, "with-kit")
    _add(conn, "without-kit", 75)
    kit = ApplicationKit(cv_variant="java", note="n", recruiter_message="m")
    save_kit(conn, "with-kit", "hash", "kit-profile", "kit-prompt", kit, 0, 0, "2026-10-19")

    assert [m.kit for m in _inbox(conn)] == [kit, None]
