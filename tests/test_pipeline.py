import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import anthropic
import httpx2
import pytest

from argospipe import config as config_module
from argospipe import pipeline
from argospipe.config import (
    AtsSourceConfig,
    CandidateProfile,
    Config,
    FileSourceConfig,
    Preferences,
    Profile,
)
from argospipe.core.extract import extract
from argospipe.core.fingerprint import fingerprint
from argospipe.core.models import JobRecord, RunResult
from argospipe.core.schemas import ApplicationKit, MatchResult
from argospipe.db import connect, migrate
from argospipe.db.repo import set_job_status
from argospipe.llm.common import LLMOutputError
from argospipe.llm.provider import Usage
from argospipe.llm.schemas import ProfileExtraction
from argospipe.sources.ashby import AshbySource
from argospipe.sources.bamboohr import BambooHRSource
from argospipe.sources.base import RawJob, Source
from argospipe.sources.greenhouse import GreenhouseSource
from argospipe.sources.lever import LeverSource
from argospipe.sources.recruitee import RecruiteeSource

DESCRIPTION = "We build backend services in Python and PostgreSQL. Fully remote team."
PROFILE = Profile(
    profile=CandidateProfile(
        roles=["Backend Engineer"], seniority="senior", stack=["Python", "PostgreSQL"]
    ),
    preferences=Preferences(min_seniority="senior", excluded_companies=["Evil Corp"]),
)


def raw(
    title: str, company: str, description: str | None = DESCRIPTION, external_id: str = ""
) -> RawJob:
    return RawJob(
        title=title,
        company=company,
        url=f"https://example.com/{company}/{title}",
        location="Remote",
        description=description,
        source="fake",
        external_id=external_id or f"{company}-{title}",
    )


JOBS = [
    raw("Senior Backend Engineer", "Acme"),
    raw("Senior Python Engineer", "Globex"),
    raw("Senior Backend Engineer", "Evil Corp"),
    raw("Junior Backend Engineer", "Initech"),
    raw("Senior Backend Engineer", "Hooli", description="   "),
]


class FakeSource:
    def __init__(self, jobs: list[RawJob], name: str = "fake") -> None:
        self.name = name
        self.jobs = jobs

    async def fetch(self) -> list[RawJob]:
        return self.jobs


class FailingSource:
    name = "broken"

    async def fetch(self) -> list[RawJob]:
        raise RuntimeError("board is down")


class FakeProvider:
    def __init__(
        self,
        usage: Usage | None = None,
        fail_for: str | None = None,
        scores: dict[str, int] | None = None,
        ineligible: tuple[str, ...] = (),
        kit_fail_for: str | None = None,
    ) -> None:
        self.usage = usage or Usage(tokens_in=1000, tokens_out=100)
        self.fail_for = fail_for
        self.scores = scores or {}
        self.ineligible = ineligible
        self.calls: list[JobRecord] = []
        self.kit_calls: list[JobRecord] = []
        self.kit_fail_for = kit_fail_for

    async def extract_profile(self, cv_text: str) -> tuple[ProfileExtraction, Usage]:
        raise AssertionError("not used")

    async def match(
        self, profile: CandidateProfile, preferences: Preferences, job: JobRecord
    ) -> tuple[MatchResult, Usage]:
        self.calls.append(job)
        if job.company == self.fail_for:
            raise LLMOutputError(self.usage)
        result = MatchResult(
            score=self.scores.get(job.company, 80),
            seniority_match="match",
            remote_eligible="no" if job.company in self.ineligible else "yes",
            summary=f"{job.company} fits.",
        )
        return result, self.usage

    async def kit(
        self, profile: CandidateProfile, cv_variants: dict[str, list[str]], job: JobRecord
    ) -> tuple[ApplicationKit, Usage]:
        self.kit_calls.append(job)
        await asyncio.sleep(0)
        if job.company == self.kit_fail_for:
            raise LLMOutputError(Usage(tokens_in=0, tokens_out=0))
        kit = ApplicationKit(
            cv_variant=next(iter(cv_variants)),
            note=f"Note for {job.company}.",
            recruiter_message=f"Hello {job.company}.",
        )
        return kit, Usage(tokens_in=500, tokens_out=200)


@pytest.fixture
def conn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sqlite3.Connection]:
    monkeypatch.setenv(config_module.HOME_ENV, str(tmp_path))
    connection = connect(config_module.db_path())
    migrate(connection)
    yield connection
    connection.close()


def run(
    conn: sqlite3.Connection,
    provider: FakeProvider | None,
    sources: list[Source],
    config: Config | None = None,
    *,
    dry_run: bool = False,
    max_matches: int | None = None,
    profile: Profile = PROFILE,
) -> RunResult:
    return asyncio.run(
        pipeline.run(
            config or Config(),
            profile,
            provider=provider,
            sources=sources,
            conn=conn,
            profile_version="pv1",
            dry_run=dry_run,
            max_matches=max_matches,
            now="2026-10-01T10:00:00+00:00",
        )
    )


def test_run_matches_discards_and_reports_stats(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()

    result = run(conn, provider, [FakeSource(JOBS)], max_matches=1)

    assert result.sources[0].ok and result.sources[0].fetched == 5
    assert result.new_count == 5
    assert result.missing_description_count == 1
    assert len(provider.calls) == 1
    assert result.matched_count == 1
    assert result.matches[0].result.score == 80
    stages = {discard.stage for discard in result.discards}
    assert stages == {"prefiltered_out", "ranked_out"}
    assert result.discarded_count == 3
    reasons = [reason for discard in result.discards for reason in discard.reasons]
    assert any("Evil Corp is excluded" in reason for reason in reasons)
    assert any("below minimum senior" in reason for reason in reasons)
    assert (result.tokens_in, result.tokens_out) == (1000, 100)
    assert result.cost_usd == pytest.approx(0.00015)

    run_jobs = conn.execute("SELECT stage, COUNT(*) FROM run_jobs GROUP BY stage").fetchall()
    assert dict(map(tuple, run_jobs)) == {"matched": 1, "prefiltered_out": 2, "ranked_out": 1}
    row = conn.execute("SELECT status, stats, cost_usd FROM runs").fetchone()
    assert row["status"] == "finished"
    assert row["cost_usd"] == pytest.approx(0.00015)
    stats = json.loads(row["stats"])
    assert stats["matched"] == 1
    assert stats["discarded"] == {"prefiltered_out": 2, "ranked_out": 1}
    assert stats["missing_description"] == 1


def test_discarded_offer_does_not_take_a_match_slot(conn: sqlite3.Connection) -> None:
    run(conn, None, [FakeSource(JOBS)], dry_run=True)
    discarded = conn.execute("SELECT fingerprint FROM jobs WHERE company = 'Acme'").fetchone()[
        "fingerprint"
    ]
    set_job_status(conn, discarded, "discarded", None, "2026-10-02")
    provider = FakeProvider()

    result = run(conn, provider, [FakeSource(JOBS)], max_matches=1)

    assert result.matched_count == 1
    assert all(job.company != "Acme" for job in provider.calls)
    assert len(provider.calls) == 1


def test_second_run_makes_no_provider_calls(conn: sqlite3.Connection) -> None:
    first = FakeProvider()
    run(conn, first, [FakeSource(JOBS)])
    assert len(first.calls) == 2

    second = FakeProvider()
    result = run(conn, second, [FakeSource(JOBS)])

    assert second.calls == []
    assert result.new_count == 0
    assert result.matched_count == 0
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 2


def test_cost_cap_stops_matching(conn: sqlite3.Connection) -> None:
    jobs = [raw(f"Senior Backend Engineer {n}", f"Company {n}") for n in range(4)]
    provider = FakeProvider()
    config = Config(max_cost_per_run_usd=0.00025, match_concurrency=1)

    result = run(conn, provider, [FakeSource(jobs)], config)

    assert len(provider.calls) == 2
    assert result.matched_count == 2
    assert result.cost_cap_reached is True
    stats = json.loads(conn.execute("SELECT stats FROM runs").fetchone()["stats"])
    assert stats["cost_cap_reached"] is True


def test_failing_source_does_not_stop_the_run(conn: sqlite3.Connection) -> None:
    result = run(conn, FakeProvider(), [FailingSource(), FakeSource(JOBS)])

    broken, fake = result.sources
    assert (broken.ok, broken.error, broken.fetched) == (False, "board is down", 0)
    assert fake.ok
    assert result.matched_count == 2


@pytest.mark.parametrize(
    ("ats", "expected"),
    [
        ("greenhouse", GreenhouseSource),
        ("lever", LeverSource),
        ("ashby", AshbySource),
        ("bamboohr", BambooHRSource),
        ("recruitee", RecruiteeSource),
    ],
)
def test_build_source_builds_every_ats(
    ats: Literal["greenhouse", "lever", "ashby", "bamboohr", "recruitee"],
    expected: type[Source],
) -> None:
    source = pipeline.build_source(AtsSourceConfig(ats=ats, slug="acme", name="Acme"))

    assert isinstance(source, expected)
    assert source.name == "Acme"


def test_missing_description_never_reaches_provider(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()
    jobs = [raw("Senior Backend Engineer", "Acme", description=None), JOBS[1]]

    result = run(conn, provider, [FakeSource(jobs)])

    assert [job.company for job in provider.calls] == ["Globex"]
    assert result.missing_description_count == 1


def test_dry_run_makes_no_provider_calls(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()

    result = run(conn, provider, [FakeSource(JOBS)], dry_run=True)

    assert provider.calls == []
    assert result.matches == []
    assert result.cost_usd == 0
    assert result.new_count == 5
    assert result.discarded_count == 2


def test_failed_match_counts_cost_and_run_continues(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(fail_for="Acme")

    result = run(conn, provider, [FakeSource(JOBS)])

    assert len(provider.calls) == 2
    assert result.failed_count == 1
    assert [match.job.company for match in result.matches] == ["Globex"]
    assert result.cost_usd == pytest.approx(0.0003)


class ApiErrorProvider(FakeProvider):
    async def match(
        self, profile: CandidateProfile, preferences: Preferences, job: JobRecord
    ) -> tuple[MatchResult, Usage]:
        if job.company == "Acme":
            request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            raise anthropic.APIError(
                "service unavailable",
                request,
                body=None,
            )
        return await super().match(profile, preferences, job)


def test_api_error_records_unscored_failed(conn: sqlite3.Connection) -> None:
    result = run(conn, ApiErrorProvider(), [FakeSource(JOBS)])

    assert result.failed_count == 1
    failed = [u for u in result.unscored if u.kind == "failed"]
    assert len(failed) == 1
    acme_fp = fingerprint("Acme", "Senior Backend Engineer")
    assert failed[0].fingerprint == acme_fp
    assert "service unavailable" in failed[0].reasons[0]
    assert [match.job.company for match in result.matches] == ["Globex"]


def test_run_without_price_for_model_fails_before_matching(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="No price for model"):
        run(conn, FakeProvider(), [FakeSource(JOBS)], Config(model="unknown-model"))


def test_prefilter_uses_profile_stack(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()
    java = raw(
        "Senior Backend Engineer", "Umbrella", description="We use Java, Kotlin and Spring Boot."
    )

    result = run(conn, provider, [FakeSource([java])])

    assert provider.calls == []
    assert result.discards[0].stage == "prefiltered_out"
    assert "shares nothing with the profile" in result.discards[0].reasons[0]


class CrashingProvider(FakeProvider):
    async def match(
        self, profile: CandidateProfile, preferences: Preferences, job: JobRecord
    ) -> tuple[MatchResult, Usage]:
        if job.company == "Acme":
            raise RuntimeError("provider bug")
        await asyncio.sleep(0.05)
        return await super().match(profile, preferences, job)


def test_unexpected_error_waits_for_other_matches_then_fails(conn: sqlite3.Connection) -> None:
    with pytest.raises(RuntimeError, match="provider bug"):
        run(conn, CrashingProvider(), [FakeSource(JOBS)])

    saved = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    assert saved == 1


class RaisingFetchSource:
    name = "raising"

    async def fetch(self) -> list[RawJob]:
        raise ValueError("bad payload")


class SlowSource:
    name = "slow"

    async def fetch(self) -> list[RawJob]:
        await asyncio.sleep(5)
        return []


def test_stale_job_is_closed_and_not_matched(conn: sqlite3.Connection) -> None:
    run(conn, FakeProvider(), [FakeSource(JOBS[:1])])
    conn.execute("UPDATE jobs SET last_seen = '2026-09-01T10:00:00+00:00'")
    conn.execute("DELETE FROM matches")
    provider = FakeProvider()

    result = run(conn, provider, [FakeSource([])])

    assert result.closed_count == 1
    assert provider.calls == []
    assert conn.execute("SELECT status FROM jobs").fetchone()["status"] == "closed"
    assert (
        json.loads(conn.execute("SELECT stats FROM runs ORDER BY id DESC").fetchone()["stats"])[
            "closed"
        ]
        == 1
    )


def test_dry_run_closes_stale_jobs(conn: sqlite3.Connection) -> None:
    run(conn, FakeProvider(), [FakeSource(JOBS[:1])])
    conn.execute("UPDATE jobs SET last_seen = '2026-09-01T10:00:00+00:00'")

    result = run(conn, None, [FakeSource([])], dry_run=True)

    assert result.closed_count == 1


def test_closed_job_seen_again_is_reopened(conn: sqlite3.Connection) -> None:
    run(conn, FakeProvider(), [FakeSource(JOBS[:1])])
    conn.execute("UPDATE jobs SET status = 'closed', last_seen = '2026-09-01T10:00:00+00:00'")

    run(conn, FakeProvider(), [FakeSource(JOBS[:1])])

    row = conn.execute("SELECT status, last_seen FROM jobs").fetchone()
    assert (row["status"], row["last_seen"]) == ("open", "2026-10-01T10:00:00+00:00")


def test_source_failing_at_construction_is_isolated(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(source: object) -> Source:
        raise RuntimeError("cannot build")

    monkeypatch.setattr(pipeline, "build_source", boom)
    config = Config(sources=[FileSourceConfig(path=tmp_path / "jobs.json")])

    result = asyncio.run(
        pipeline.run(config, PROFILE, provider=FakeProvider(), conn=conn, profile_version="pv1")
    )

    assert [(s.ok, s.error) for s in result.sources] == [(False, "cannot build")]


def test_source_raising_in_fetch_is_isolated(conn: sqlite3.Connection) -> None:
    result = run(conn, FakeProvider(), [RaisingFetchSource(), FakeSource(JOBS)])

    assert [s.ok for s in result.sources] == [False, True]
    assert result.sources[0].error == "bad payload"


def test_source_timeout_is_isolated(conn: sqlite3.Connection) -> None:
    result = run(
        conn, FakeProvider(), [SlowSource(), FakeSource(JOBS)], Config(source_timeout_s=0.01)
    )

    slow, fake = result.sources
    assert (slow.ok, slow.error) == (False, "timed out after 0.01s")
    assert fake.ok
    assert result.matched_count == 2


def test_failed_source_blocks_closing_live_offers(conn: sqlite3.Connection) -> None:
    run(conn, FakeProvider(), [FakeSource(JOBS[:1])])
    conn.execute("UPDATE jobs SET last_seen = '2026-09-01T10:00:00+00:00'")

    result = run(conn, None, [FakeSource([]), FailingSource()], dry_run=True)

    assert result.closed_count == 0
    assert conn.execute("SELECT status FROM jobs").fetchone()["status"] == "open"


def test_source_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError):
        Config(source_timeout_s=0)


def test_run_collapses_country_variants_of_one_posting(conn: sqlite3.Connection) -> None:
    variants = [
        raw("Senior Backend Engineer", "Acme", external_id=key).model_copy(
            update={"location": location}
        )
        for key, location in (("ar", "Argentina"), ("co", "Colombia"), ("mx", "Argentina"))
    ]

    result = run(conn, None, [FakeSource(variants)], dry_run=True)

    assert result.new_count == 1
    assert {link.external_id for link in result.links} == {"ar", "co", "mx"}
    assert len({link.fingerprint for link in result.links}) == 1
    [location] = conn.execute("SELECT location FROM jobs").fetchone()
    assert location == "Argentina; Colombia"


@pytest.mark.parametrize(
    "later",
    [("Colombia", "Argentina"), ("Mexico",)],
    ids=["country order", "country set"],
)
def test_location_change_keeps_one_job(conn: sqlite3.Connection, later: tuple[str, ...]) -> None:
    def variants(locations: tuple[str, ...]) -> list[RawJob]:
        return [
            raw("Senior Backend Engineer", "Acme", external_id=str(n)).model_copy(
                update={"location": location}
            )
            for n, location in enumerate(locations)
        ]

    first = run(conn, None, [FakeSource(variants(("Argentina", "Colombia")))], dry_run=True)

    second = run(conn, None, [FakeSource(variants(later))], dry_run=True)

    assert second.new_count == 0
    assert second.links[0].fingerprint == first.links[0].fingerprint
    [row] = conn.execute("SELECT location, status FROM jobs").fetchall()
    assert (row["location"], row["status"]) == ("; ".join(later), "open")


def test_run_closes_orphan_jobs_and_keeps_linked_ones(conn: sqlite3.Connection) -> None:
    run(conn, None, [FakeSource(JOBS[:2])], dry_run=True)
    conn.execute("DELETE FROM job_sources WHERE external_id = ?", (JOBS[0].external_id,))
    conn.commit()

    result = run(conn, None, [FakeSource([])], dry_run=True)

    assert result.closed_count == 1
    statuses = dict(conn.execute("SELECT company, status FROM jobs").fetchall())
    assert statuses == {"Acme": "closed", "Globex": "open"}


def test_run_fills_links_for_ingested_jobs(conn: sqlite3.Connection) -> None:
    result = run(conn, FakeProvider(), [FakeSource(JOBS)])

    assert len(result.links) == 5
    for link, job in zip(result.links, JOBS, strict=True):
        assert link.source == job.source
        assert link.external_id == job.external_id
        assert link.fingerprint == fingerprint(job.company, job.title)


def test_run_fills_unscored_for_missing_description_and_failed_match(
    conn: sqlite3.Connection,
) -> None:
    provider = FakeProvider(fail_for="Acme")

    result = run(conn, provider, [FakeSource(JOBS)])

    missing = [u for u in result.unscored if u.kind == "missing_description"]
    assert len(missing) == 1
    hooli_fp = fingerprint("Hooli", "Senior Backend Engineer")
    assert missing[0].fingerprint == hooli_fp

    failed = [u for u in result.unscored if u.kind == "failed"]
    assert len(failed) == 1
    acme_fp = fingerprint("Acme", "Senior Backend Engineer")
    assert failed[0].fingerprint == acme_fp
    assert failed[0].reasons


def test_structured_modality_survives_extract(conn: sqlite3.Connection) -> None:
    job = raw(
        "Senior Backend Engineer",
        "Acme",
        description="Collaboration hubs only; no remote/hybrid wording.",
    )
    job.modality = "hybrid"

    run(conn, FakeProvider(), [FakeSource([job])])

    row = conn.execute("SELECT modality FROM jobs").fetchone()
    assert row["modality"] == "hybrid"


def test_record_preserves_modality_before_extract() -> None:
    raw_job = RawJob(
        title="Engineer",
        company="Co",
        url="https://example.com/1",
        modality="remote",
        description="",
        source="lever:acme",
        external_id="1",
    )
    record = pipeline._record(raw_job, "2026-10-01")
    assert record.modality == "remote"
    assert extract(record).modality == "remote"


def test_matched_offers_not_fetched_this_run_keep_their_links(conn: sqlite3.Connection) -> None:
    page = "https://himalayas.app/companies/acme/jobs/backend"
    offer = raw("Senior Backend Engineer", "Acme", external_id=page).model_copy(
        update={"source": "himalayas"}
    )
    run(conn, None, [FakeSource([offer])], dry_run=True)

    result = run(conn, FakeProvider(), [FailingSource()])

    assert result.matched_count == 1
    assert [(link.source, link.external_id) for link in result.links] == [("himalayas", page)]
    assert result.links[0].fingerprint == result.matches[0].job.fingerprint


KIT_PROFILE = PROFILE.model_copy(update={"cv_variants": {"java": ["java"], "py": ["python"]}})
KIT_JOBS = [
    raw("Senior Backend Engineer", "Acme"),
    raw("Senior Python Engineer", "Globex"),
    raw("Senior Platform Engineer", "Initrode"),
    raw("Senior Data Engineer", "Umbrella"),
]
KIT_SCORES = {"Acme": 90, "Globex": 80, "Initrode": 79, "Umbrella": 95}


def test_kit_only_for_strong_eligible_matches(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores=KIT_SCORES, ineligible=("Umbrella",))

    result = run(conn, provider, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)

    assert sorted(job.company for job in provider.kit_calls) == ["Acme", "Globex"]
    kits = {match.job.company: match.kit for match in result.matches}
    assert kits["Acme"] is not None and kits["Acme"].cv_variant == "java"
    assert kits["Initrode"] is None
    assert kits["Umbrella"] is None


def test_kit_threshold_comes_from_config(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores=KIT_SCORES)

    run(conn, provider, [FakeSource(KIT_JOBS)], Config(kit_threshold=91), profile=KIT_PROFILE)

    assert [job.company for job in provider.kit_calls] == ["Umbrella"]


def test_no_cv_variants_means_no_kit_call(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores=KIT_SCORES)

    result = run(conn, provider, [FakeSource(KIT_JOBS)])

    assert provider.kit_calls == []
    assert all(match.kit is None for match in result.matches)


def test_kit_cost_is_added_to_run_and_kept_apart(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores={"Acme": 90, "Globex": 50})

    result = run(conn, provider, [FakeSource(JOBS)], profile=KIT_PROFILE)

    kit_cost = (500 * 0.10 + 200 * 0.50) / 1_000_000
    assert result.kit_cost_usd == pytest.approx(kit_cost)
    assert result.cost_usd == pytest.approx(0.0003 + kit_cost)
    assert (result.tokens_in, result.tokens_out) == (2500, 400)
    row = conn.execute("SELECT cost_usd, kit_cost_usd FROM runs").fetchone()
    assert row["cost_usd"] == pytest.approx(0.0003 + kit_cost)
    assert row["kit_cost_usd"] == pytest.approx(kit_cost)


def test_kit_is_cached_by_job_and_prompt_version(conn: sqlite3.Connection) -> None:
    run(conn, FakeProvider(scores=KIT_SCORES), [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)
    conn.execute("DELETE FROM matches")
    conn.commit()

    second = FakeProvider(scores=KIT_SCORES)
    result = run(conn, second, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)

    assert len(second.calls) == 4
    assert second.kit_calls == []
    kits = {match.job.company: match.kit for match in result.matches}
    assert kits["Acme"] is not None and kits["Acme"].note == "Note for Acme."
    assert result.kit_cost_usd == 0


def test_kit_respects_cost_cap(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores=KIT_SCORES)
    config = Config(max_cost_per_run_usd=0.0004, match_concurrency=1)

    result = run(conn, provider, [FakeSource(KIT_JOBS[:2])], config, profile=KIT_PROFILE)

    assert len(provider.calls) == 2
    assert len(provider.kit_calls) == 1
    assert result.cost_cap_reached is True


def test_missing_kit_is_retried_on_next_run_without_rematching(conn: sqlite3.Connection) -> None:
    first = FakeProvider(scores=KIT_SCORES, kit_fail_for="Acme")
    run(conn, first, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)

    second = FakeProvider(scores=KIT_SCORES)
    result = run(conn, second, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)

    assert second.calls == []
    assert [job.company for job in second.kit_calls] == ["Acme"]
    assert [(m.job.company, m.kit is not None) for m in result.matches] == [("Acme", True)]
    assert result.matched_count == 0

    third = FakeProvider(scores=KIT_SCORES)
    run(conn, third, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)
    assert third.kit_calls == []


def test_concurrent_kits_never_exceed_cost_cap(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores=KIT_SCORES)
    config = Config(max_cost_per_run_usd=0.0004, match_concurrency=4)

    result = run(conn, provider, [FakeSource(KIT_JOBS[:2])], config, profile=KIT_PROFILE)

    assert len(provider.kit_calls) == 1
    assert result.cost_cap_reached is True


def test_last_kit_that_reaches_cap_marks_cost_cap_reached(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(scores=KIT_SCORES)
    config = Config(max_cost_per_run_usd=0.00025)

    result = run(conn, provider, [FakeSource(KIT_JOBS[:1])], config, profile=KIT_PROFILE)

    assert len(provider.kit_calls) == 1
    assert result.cost_usd >= config.max_cost_per_run_usd
    assert result.cost_cap_reached is True


def test_kit_retry_skips_ineligible_matches(conn: sqlite3.Connection) -> None:
    first = FakeProvider(scores=KIT_SCORES, ineligible=("Umbrella",), kit_fail_for="Acme")
    run(conn, first, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)

    second = FakeProvider(scores=KIT_SCORES, ineligible=("Umbrella",))
    result = run(conn, second, [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)

    assert [job.company for job in second.kit_calls] == ["Acme"]
    assert [match.job.company for match in result.matches] == ["Acme"]


def test_cv_variants_edit_regenerates_kits_without_rematching(conn: sqlite3.Connection) -> None:
    run(conn, FakeProvider(scores=KIT_SCORES), [FakeSource(KIT_JOBS)], profile=KIT_PROFILE)
    edited = KIT_PROFILE.model_copy(update={"cv_variants": {"java": ["java", "kafka"]}})

    second = FakeProvider(scores=KIT_SCORES)
    run(conn, second, [FakeSource(KIT_JOBS)], profile=edited)

    assert second.calls == []
    assert sorted(job.company for job in second.kit_calls) == ["Acme", "Globex", "Umbrella"]


def test_max_applications_from_config_decides_who_is_ranked_out(
    conn: sqlite3.Connection,
) -> None:
    crowded = raw("Senior Backend Engineer", "Crowded").model_copy(
        update={"applications_count": 200}
    )
    quiet = raw("Senior Data Platform Engineer", "Quiet").model_copy(
        update={"applications_count": 50}
    )

    strict = FakeProvider()
    run(
        conn,
        strict,
        [FakeSource([crowded, quiet])],
        Config(max_applications=100),
        max_matches=1,
    )
    assert [job.company for job in strict.calls] == ["Quiet"]


def test_pending_kit_matches_keep_their_board_credit(conn: sqlite3.Connection) -> None:
    page = "https://jobicy.com/jobs/acme-backend"
    offer = raw("Senior Backend Engineer", "Acme", external_id=page).model_copy(
        update={"source": "jobicy"}
    )
    run(conn, FakeProvider(scores=KIT_SCORES), [FakeSource([offer])])

    result = run(conn, FakeProvider(scores=KIT_SCORES), [FailingSource()], profile=KIT_PROFILE)

    assert [(m.job.company, m.kit is not None) for m in result.matches] == [("Acme", True)]
    assert [(link.source, link.external_id) for link in result.links] == [("jobicy", page)]


@pytest.mark.parametrize("empty", [None, "   "], ids=["none", "blank"])
@pytest.mark.parametrize("same_run", [True, False], ids=["same run", "later run"])
def test_source_without_description_keeps_the_stored_one(
    conn: sqlite3.Connection, empty: str | None, same_run: bool
) -> None:
    first = FakeSource([raw("Senior Backend Engineer", "Acme", external_id="a")], name="a")
    bare = raw("Senior Backend Engineer", "Acme", description=empty, external_id="b")
    second = FakeSource([bare.model_copy(update={"source": "other"})], name="b")

    if same_run:
        result = run(conn, FakeProvider(), [first, second])
    else:
        run(conn, None, [first], dry_run=True)
        result = run(conn, FakeProvider(), [second])

    [row] = conn.execute("SELECT description, text_hash FROM jobs").fetchall()
    assert row["description"] == DESCRIPTION
    assert row["text_hash"] is not None
    assert result.missing_description_count == 0
    assert result.matched_count == 1
