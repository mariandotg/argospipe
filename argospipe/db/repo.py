import json
import sqlite3
from dataclasses import dataclass
from datetime import date

from argospipe.core.models import Discard, JobRecord, OfferLink, RunMatch, RunResult
from argospipe.core.prefilter import age_days
from argospipe.core.schemas import ApplicationKit, MatchResult


@dataclass(frozen=True)
class EvalSampleJob:
    fingerprint: str
    title: str
    company: str
    location: str | None
    description: str | None
    score: int | None


def _blank_to_none(text: str | None) -> str | None:
    return text if text and text.strip() else None


def upsert_job(conn: sqlite3.Connection, job: JobRecord, now: str) -> None:
    conn.execute(
        """
        INSERT INTO jobs (
            fingerprint, company, title, location, modality, seniority, stack, lang,
            description, text_hash, url, first_seen, last_seen, status, posted_at,
            applications_count, salary_min, salary_max, salary_currency, salary_period
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (fingerprint) DO UPDATE SET
            company = excluded.company,
            title = excluded.title,
            location = COALESCE(excluded.location, jobs.location),
            modality = CASE WHEN excluded.description IS NULL
                THEN COALESCE(excluded.modality, jobs.modality) ELSE excluded.modality END,
            seniority = CASE WHEN excluded.description IS NULL
                THEN COALESCE(excluded.seniority, jobs.seniority) ELSE excluded.seniority END,
            stack = CASE WHEN excluded.description IS NULL
                THEN COALESCE(NULLIF(excluded.stack, '[]'), jobs.stack) ELSE excluded.stack END,
            lang = CASE WHEN excluded.description IS NULL
                THEN COALESCE(excluded.lang, jobs.lang) ELSE excluded.lang END,
            description = COALESCE(excluded.description, jobs.description),
            text_hash = COALESCE(excluded.text_hash, jobs.text_hash),
            url = COALESCE(excluded.url, jobs.url),
            last_seen = excluded.last_seen,
            status = excluded.status,
            posted_at = COALESCE(excluded.posted_at, jobs.posted_at),
            applications_count = COALESCE(excluded.applications_count, jobs.applications_count),
            salary_min = COALESCE(excluded.salary_min, jobs.salary_min),
            salary_max = COALESCE(excluded.salary_max, jobs.salary_max),
            salary_currency = COALESCE(excluded.salary_currency, jobs.salary_currency),
            salary_period = COALESCE(excluded.salary_period, jobs.salary_period)
        """,
        (
            job.fingerprint,
            job.company,
            job.title,
            _blank_to_none(job.location),
            _blank_to_none(job.modality),
            _blank_to_none(job.seniority),
            json.dumps(job.stack),
            _blank_to_none(job.lang),
            _blank_to_none(job.description),
            _blank_to_none(job.text_hash),
            _blank_to_none(job.url),
            now,
            now,
            job.status,
            job.posted_at,
            job.applications_count,
            job.salary_min,
            job.salary_max,
            job.salary_currency,
            job.salary_period,
        ),
    )


def add_job_source(
    conn: sqlite3.Connection, fingerprint: str, source: str, external_id: str, url: str | None
) -> None:
    conn.execute(
        """
        INSERT INTO job_sources (fingerprint, source, external_id, url)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (source, external_id) DO UPDATE SET
            fingerprint = excluded.fingerprint,
            url = excluded.url
        """,
        (fingerprint, source, external_id, url),
    )


def start_run(conn: sqlite3.Connection, started_at: str) -> int:
    cursor = conn.execute(
        "INSERT INTO runs (started_at, status) VALUES (?, ?)", (started_at, "running")
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    finished_at: str,
    status: str,
    stats: dict[str, object],
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    kit_cost_usd: float,
) -> None:
    conn.execute(
        """
        UPDATE runs SET finished_at = ?, status = ?, stats = ?, tokens_in = ?,
            tokens_out = ?, cost_usd = ?, kit_cost_usd = ?
        WHERE id = ?
        """,
        (
            finished_at,
            status,
            json.dumps(stats),
            tokens_in,
            tokens_out,
            cost_usd,
            kit_cost_usd,
            run_id,
        ),
    )


def run_cost_totals(conn: sqlite3.Connection) -> tuple[int, float, float]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS runs, COALESCE(SUM(cost_usd - kit_cost_usd), 0) AS matching,
            COALESCE(SUM(kit_cost_usd), 0) AS kits
        FROM runs
        """
    ).fetchone()
    return int(row["runs"]), float(row["matching"]), float(row["kits"])


def record_run_job(
    conn: sqlite3.Connection, run_id: int, fingerprint: str, stage: str, reasons: list[str]
) -> None:
    conn.execute(
        """
        INSERT INTO run_jobs (run_id, fingerprint, stage, reasons)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (run_id, fingerprint) DO UPDATE SET
            stage = excluded.stage,
            reasons = excluded.reasons
        """,
        (run_id, fingerprint, stage, json.dumps(reasons)),
    )


def get_cached_match(
    conn: sqlite3.Connection,
    fingerprint: str,
    text_hash: str,
    profile_version: str,
    prompt_version: str,
    model: str,
    provider: str,
) -> MatchResult | None:
    row = conn.execute(
        """
        SELECT result FROM matches
        WHERE fingerprint = ? AND text_hash = ? AND profile_version = ?
            AND prompt_version = ? AND model = ? AND provider = ?
        """,
        (fingerprint, text_hash, profile_version, prompt_version, model, provider),
    ).fetchone()
    return MatchResult.model_validate_json(row["result"]) if row is not None else None


def save_match(
    conn: sqlite3.Connection,
    fingerprint: str,
    text_hash: str,
    profile_version: str,
    prompt_version: str,
    model: str,
    provider: str,
    result: MatchResult,
    tokens_in: int,
    tokens_out: int,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO matches (
            fingerprint, text_hash, profile_version, prompt_version, model, provider,
            score, result, tokens_in, tokens_out, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (fingerprint, text_hash, profile_version, prompt_version, model, provider)
            DO NOTHING
        """,
        (
            fingerprint,
            text_hash,
            profile_version,
            prompt_version,
            model,
            provider,
            result.score,
            result.model_dump_json(),
            tokens_in,
            tokens_out,
            created_at,
        ),
    )


def get_cached_kit(
    conn: sqlite3.Connection,
    fingerprint: str,
    text_hash: str,
    profile_version: str,
    prompt_version: str,
) -> ApplicationKit | None:
    row = conn.execute(
        """
        SELECT result FROM kits
        WHERE fingerprint = ? AND text_hash = ? AND profile_version = ? AND prompt_version = ?
        """,
        (fingerprint, text_hash, profile_version, prompt_version),
    ).fetchone()
    return ApplicationKit.model_validate_json(row["result"]) if row is not None else None


def save_kit(
    conn: sqlite3.Connection,
    fingerprint: str,
    text_hash: str,
    profile_version: str,
    prompt_version: str,
    kit: ApplicationKit,
    tokens_in: int,
    tokens_out: int,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO kits (
            fingerprint, text_hash, profile_version, prompt_version, result,
            tokens_in, tokens_out, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (fingerprint, text_hash, profile_version, prompt_version) DO NOTHING
        """,
        (
            fingerprint,
            text_hash,
            profile_version,
            prompt_version,
            kit.model_dump_json(),
            tokens_in,
            tokens_out,
            created_at,
        ),
    )


def strong_matches_without_kit(
    conn: sqlite3.Connection,
    profile_version: str,
    match_prompt_version: str,
    model: str,
    provider: str,
    kit_prompt_version: str,
    kit_threshold: int,
    kit_profile_version: str,
) -> list[tuple[JobRecord, MatchResult]]:
    rows = conn.execute(
        """
        SELECT jobs.*, matches.result AS match_result FROM jobs
        JOIN matches ON matches.fingerprint = jobs.fingerprint
            AND matches.text_hash = jobs.text_hash
        WHERE jobs.status = 'open'
            AND matches.profile_version = ?
            AND matches.prompt_version = ?
            AND matches.model = ?
            AND matches.provider = ?
            AND matches.score >= ?
            AND json_extract(matches.result, '$.remote_eligible') != 'no'
            AND NOT EXISTS (
                SELECT 1 FROM job_status
                WHERE job_status.fingerprint = jobs.fingerprint
                    AND job_status.status IN ('applied', 'discarded')
            )
            AND NOT EXISTS (
                SELECT 1 FROM kits
                WHERE kits.fingerprint = jobs.fingerprint
                    AND kits.text_hash = jobs.text_hash
                    AND kits.profile_version = ?
                    AND kits.prompt_version = ?
            )
        ORDER BY jobs.fingerprint
        """,
        (
            profile_version,
            match_prompt_version,
            model,
            provider,
            kit_threshold,
            kit_profile_version,
            kit_prompt_version,
        ),
    ).fetchall()
    found = []
    for row in rows:
        data = dict(row)
        match = MatchResult.model_validate_json(data.pop("match_result"))
        job = JobRecord.model_validate({**data, "stack": json.loads(data["stack"])})
        found.append((job, match))
    return found


def open_jobs_without_match(
    conn: sqlite3.Connection,
    profile_version: str,
    prompt_version: str,
    model: str,
    provider: str,
) -> list[JobRecord]:
    rows = conn.execute(
        """
        SELECT jobs.* FROM jobs
        WHERE jobs.status = 'open'
            AND NOT EXISTS (
                SELECT 1 FROM matches
                WHERE matches.fingerprint = jobs.fingerprint
                    AND matches.text_hash = jobs.text_hash
                    AND matches.profile_version = ?
                    AND matches.prompt_version = ?
                    AND matches.model = ?
                    AND matches.provider = ?
            )
            AND NOT EXISTS (
                SELECT 1 FROM job_status
                WHERE job_status.fingerprint = jobs.fingerprint
                    AND job_status.status = 'discarded'
            )
        ORDER BY jobs.fingerprint
        """,
        (profile_version, prompt_version, model, provider),
    ).fetchall()
    return [
        JobRecord.model_validate({**dict(row), "stack": json.loads(row["stack"])}) for row in rows
    ]


def close_stale_jobs(conn: sqlite3.Connection, before: str) -> int:
    cursor = conn.execute(
        "UPDATE jobs SET status = 'closed' WHERE status = 'open' AND last_seen < ?", (before,)
    )
    return cursor.rowcount


def close_orphan_jobs(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        """
        UPDATE jobs SET status = 'closed'
        WHERE status = 'open'
            AND NOT EXISTS (
                SELECT 1 FROM job_sources WHERE job_sources.fingerprint = jobs.fingerprint
            )
        """
    )
    return cursor.rowcount


def job_exists(conn: sqlite3.Connection, fingerprint: str) -> bool:
    row = conn.execute("SELECT 1 FROM jobs WHERE fingerprint = ?", (fingerprint,)).fetchone()
    return row is not None


def count_jobs(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()
    return int(row["n"])


def _row_to_eval_sample(row: sqlite3.Row, score: int | None) -> EvalSampleJob:
    return EvalSampleJob(
        fingerprint=row["fingerprint"],
        title=row["title"],
        company=row["company"],
        location=row["location"],
        description=row["description"],
        score=score,
    )


def list_latest_matched_jobs(conn: sqlite3.Connection) -> list[EvalSampleJob]:
    rows = conn.execute(
        """
        SELECT fingerprint, score, title, company, location, description
        FROM (
            SELECT
                m.fingerprint,
                m.score,
                j.title,
                j.company,
                j.location,
                j.description,
                ROW_NUMBER() OVER (
                    PARTITION BY m.fingerprint
                    ORDER BY m.created_at DESC, m.rowid DESC
                ) AS rn
            FROM matches m
            JOIN jobs j ON j.fingerprint = m.fingerprint
        )
        WHERE rn = 1
        ORDER BY fingerprint
        """
    ).fetchall()
    return [_row_to_eval_sample(row, int(row["score"])) for row in rows]


def list_prefiltered_jobs(conn: sqlite3.Connection, exclude: set[str]) -> list[EvalSampleJob]:
    if exclude:
        placeholders = ",".join("?" for _ in exclude)
        query = f"""
            SELECT DISTINCT j.fingerprint, j.title, j.company, j.location, j.description
            FROM run_jobs rj
            JOIN jobs j ON j.fingerprint = rj.fingerprint
            WHERE rj.stage = 'prefiltered_out'
                AND TRIM(COALESCE(j.description, '')) != ''
                AND j.fingerprint NOT IN ({placeholders})
            ORDER BY j.fingerprint
        """
        rows = conn.execute(query, tuple(exclude)).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT DISTINCT j.fingerprint, j.title, j.company, j.location, j.description
            FROM run_jobs rj
            JOIN jobs j ON j.fingerprint = rj.fingerprint
            WHERE rj.stage = 'prefiltered_out'
                AND TRIM(COALESCE(j.description, '')) != ''
            ORDER BY j.fingerprint
            """
        ).fetchall()
    return [_row_to_eval_sample(row, None) for row in rows]


def job_source_links(conn: sqlite3.Connection, fingerprints: list[str]) -> list[OfferLink]:
    marks = ",".join("?" * len(fingerprints))
    rows = conn.execute(
        f"SELECT fingerprint, source, external_id FROM job_sources WHERE fingerprint IN ({marks})",
        fingerprints,
    ).fetchall()
    return [OfferLink(**dict(row)) for row in rows]


class JobIdError(ValueError):
    pass


def resolve_job_id(conn: sqlite3.Connection, prefix: str) -> str:
    if not prefix:
        raise JobIdError("Job id is empty.")
    rows = conn.execute(
        "SELECT fingerprint FROM jobs WHERE substr(fingerprint, 1, ?) = ? LIMIT 2",
        (len(prefix), prefix),
    ).fetchall()
    if not rows:
        raise JobIdError(f"No job matches id {prefix!r}.")
    if len(rows) > 1:
        raise JobIdError(f"Job id {prefix!r} is ambiguous. Use more characters.")
    return str(rows[0]["fingerprint"])


def set_job_status(
    conn: sqlite3.Connection,
    fingerprint: str,
    status: str,
    note: str | None,
    now: str,
    minutes: float | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO job_status (fingerprint, status, note, updated_at, minutes)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (fingerprint) DO UPDATE SET
            status = excluded.status,
            note = excluded.note,
            updated_at = excluded.updated_at,
            minutes = COALESCE(excluded.minutes, job_status.minutes)
        """,
        (fingerprint, status, note, now, minutes),
    )


def get_job_status(conn: sqlite3.Connection, fingerprint: str) -> dict[str, object] | None:
    row = conn.execute(
        "SELECT status, note, updated_at, minutes FROM job_status WHERE fingerprint = ?",
        (fingerprint,),
    ).fetchone()
    return dict(row) if row is not None else None


def applied_minutes(conn: sqlite3.Connection) -> list[float]:
    rows = conn.execute(
        "SELECT minutes FROM job_status WHERE minutes IS NOT NULL AND status != 'discarded'"
    ).fetchall()
    return [float(row["minutes"]) for row in rows]


def find_job_by_url(conn: sqlite3.Connection, url: str) -> str | None:
    """Exact job URL first, then any source URL that points to the same offer."""
    for query in (
        "SELECT fingerprint FROM jobs WHERE url = ? ORDER BY last_seen DESC LIMIT 1",
        "SELECT fingerprint FROM job_sources WHERE url = ? LIMIT 1",
    ):
        row = conn.execute(query, (url,)).fetchone()
        if row is not None:
            return str(row["fingerprint"])
    return None


def get_job(conn: sqlite3.Connection, fingerprint: str) -> JobRecord | None:
    row = conn.execute("SELECT * FROM jobs WHERE fingerprint = ?", (fingerprint,)).fetchone()
    if row is None:
        return None
    data = dict(row)
    return JobRecord.model_validate({**data, "stack": json.loads(data["stack"])})


def get_cached_fill(
    conn: sqlite3.Connection,
    fingerprint: str,
    fields_hash: str,
    answers_version: str,
    prompt_version: str,
    model: str,
) -> str | None:
    row = conn.execute(
        """
        SELECT result FROM fills
        WHERE fingerprint = ? AND fields_hash = ? AND answers_version = ?
            AND prompt_version = ? AND model = ?
        """,
        (fingerprint, fields_hash, answers_version, prompt_version, model),
    ).fetchone()
    return str(row["result"]) if row is not None else None


def save_fill(
    conn: sqlite3.Connection,
    fingerprint: str,
    fields_hash: str,
    answers_version: str,
    prompt_version: str,
    model: str,
    result: str,
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO fills (
            fingerprint, fields_hash, answers_version, prompt_version, model, result,
            tokens_in, tokens_out, cost_usd, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (fingerprint, fields_hash, answers_version, prompt_version, model)
        DO NOTHING
        """,
        (
            fingerprint,
            fields_hash,
            answers_version,
            prompt_version,
            model,
            result,
            tokens_in,
            tokens_out,
            cost_usd,
            created_at,
        ),
    )


def fill_cost_total(conn: sqlite3.Connection) -> float:
    row = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) AS total FROM fills").fetchone()
    return float(row["total"])


def job_statuses(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT fingerprint, status FROM job_status").fetchall()
    return {str(row["fingerprint"]): str(row["status"]) for row in rows}


def status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT status, COUNT(*) AS n FROM job_status GROUP BY status").fetchall()
    return {str(row["status"]): int(row["n"]) for row in rows}


def latest_open_matches(
    conn: sqlite3.Connection,
    profile_version: str,
    prompt_version: str,
    model: str,
    provider: str,
    kit_profile_version: str,
    kit_prompt_version: str,
) -> list[RunMatch]:
    rows = conn.execute(
        """
        SELECT jobs.*, latest.result AS match_result
        FROM (
            SELECT fingerprint, result, ROW_NUMBER() OVER (
                PARTITION BY fingerprint ORDER BY created_at DESC, rowid DESC
            ) AS rn
            FROM matches
            WHERE profile_version = ? AND prompt_version = ? AND model = ? AND provider = ?
        ) AS latest
        JOIN jobs ON jobs.fingerprint = latest.fingerprint
        WHERE latest.rn = 1 AND jobs.status = 'open'
        ORDER BY jobs.fingerprint
        """,
        (profile_version, prompt_version, model, provider),
    ).fetchall()
    found = []
    for row in rows:
        data = dict(row)
        result = MatchResult.model_validate_json(data.pop("match_result"))
        job = JobRecord.model_validate({**data, "stack": json.loads(data["stack"])})
        kit = (
            get_cached_kit(
                conn, job.fingerprint, job.text_hash, kit_profile_version, kit_prompt_version
            )
            if job.text_hash
            else None
        )
        found.append(RunMatch(job=job, result=result, kit=kit))
    return found


def inbox_matches(
    conn: sqlite3.Connection,
    latest: list[RunMatch],
    *,
    threshold: int,
    max_age_days: int | None,
    today: date,
    show_all: bool = False,
) -> list[RunMatch]:
    hidden = set()
    if not show_all:
        hidden = {
            fingerprint
            for fingerprint, status in job_statuses(conn).items()
            if status in ("applied", "discarded")
        }

    def dated(job: JobRecord) -> str:
        if job.posted_at and age_days(job.posted_at, today) is not None:
            return job.posted_at
        return job.first_seen

    def fresh(job: JobRecord) -> bool:
        age = age_days(dated(job), today)
        return max_age_days is None or age is None or age <= max_age_days

    inbox = [
        match
        for match in latest
        if match.result.score >= threshold
        and match.result.remote_eligible != "no"
        and match.job.fingerprint not in hidden
        and fresh(match.job)
    ]
    return sorted(inbox, key=lambda m: (m.result.score, dated(m.job)), reverse=True)


def latest_run(conn: sqlite3.Connection) -> RunResult | None:
    row = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    stats = json.loads(row["stats"])
    discards = [
        Discard(fingerprint=r["fingerprint"], stage=r["stage"], reasons=json.loads(r["reasons"]))
        for r in conn.execute(
            "SELECT * FROM run_jobs WHERE run_id = ? AND stage != 'matched'", (row["id"],)
        )
    ]
    return RunResult(
        run_id=row["id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        new_count=stats.get("new", 0),
        closed_count=stats.get("closed", 0),
        discarded_count=len(discards),
        missing_description_count=stats.get("missing_description", 0),
        matched_count=stats.get("matched", 0),
        failed_count=stats.get("failed", 0),
        cost_cap_reached=stats.get("cost_cap_reached", False),
        discards=discards,
        tokens_in=row["tokens_in"],
        tokens_out=row["tokens_out"],
        cost_usd=row["cost_usd"],
        kit_cost_usd=row["kit_cost_usd"],
    )


def run_matched_fingerprints(conn: sqlite3.Connection, run_id: int) -> set[str]:
    rows = conn.execute(
        "SELECT fingerprint FROM run_jobs WHERE run_id = ? AND stage = 'matched'", (run_id,)
    ).fetchall()
    return {str(row["fingerprint"]) for row in rows}
