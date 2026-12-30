import asyncio
import sqlite3
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import assert_never

import anthropic
import openai

from argospipe.config import (
    AtsSourceConfig,
    Config,
    EpamSourceConfig,
    FileSourceConfig,
    GetOnBoardSourceConfig,
    HimalayasSourceConfig,
    JobicySourceConfig,
    NotionSourceConfig,
    Profile,
    SourceConfig,
    db_path,
    kit_version,
)
from argospipe.config import profile_version as read_profile_version
from argospipe.core.extract import extract
from argospipe.core.fingerprint import fingerprint, text_hash
from argospipe.core.models import JobRecord, OfferLink, RunMatch, RunResult, SourceStatus, Unscored
from argospipe.core.normalize import normalize_company, normalize_title
from argospipe.core.prefilter import prefilter
from argospipe.core.rank import rank
from argospipe.db import connect, migrate
from argospipe.db.repo import (
    add_job_source,
    close_orphan_jobs,
    close_stale_jobs,
    finish_run,
    get_cached_kit,
    get_cached_match,
    job_exists,
    job_source_links,
    open_jobs_without_match,
    record_run_job,
    save_kit,
    save_match,
    start_run,
    strong_matches_without_kit,
    upsert_job,
)
from argospipe.llm.common import (
    KIT_PROMPT_VERSION,
    PROMPT_VERSION,
    LLMOutputError,
    pricing_error_message,
)
from argospipe.llm.factory import make_provider
from argospipe.llm.provider import LLMProvider, Usage, cost_usd
from argospipe.sources.ashby import AshbySource
from argospipe.sources.bamboohr import BambooHRSource
from argospipe.sources.base import RawJob, Source
from argospipe.sources.epam import EpamSource
from argospipe.sources.file_import import FileSource
from argospipe.sources.getonboard import GetOnBoardSource
from argospipe.sources.greenhouse import GreenhouseSource
from argospipe.sources.himalayas import HimalayasSource
from argospipe.sources.jobicy import JobicySource
from argospipe.sources.lever import LeverSource
from argospipe.sources.notion import NotionSource
from argospipe.sources.recruitee import RecruiteeSource


class _UnavailableSource:
    def __init__(self, name: str, error: str) -> None:
        self.name = name
        self.error = error

    async def fetch(self) -> list[RawJob]:
        raise NotImplementedError(self.error)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def build_source(source: SourceConfig) -> Source:
    if isinstance(source, FileSourceConfig):
        return FileSource(source)
    if isinstance(source, AtsSourceConfig):
        if source.ats == "greenhouse":
            return GreenhouseSource(source.slug, source.name)
        if source.ats == "lever":
            return LeverSource(source.slug, source.name)
        if source.ats == "ashby":
            return AshbySource(source.slug, source.name)
        if source.ats == "bamboohr":
            return BambooHRSource(source.slug, source.name)
        if source.ats == "recruitee":
            return RecruiteeSource(source.slug, source.name)
        assert_never(source.ats)
    if isinstance(source, GetOnBoardSourceConfig):
        return GetOnBoardSource(source)
    if isinstance(source, EpamSourceConfig):
        return EpamSource(source)
    if isinstance(source, HimalayasSourceConfig):
        return HimalayasSource(source)
    if isinstance(source, JobicySourceConfig):
        return JobicySource(source)
    if isinstance(source, NotionSourceConfig):
        try:
            return NotionSource(source)
        except NotImplementedError:
            return _UnavailableSource(
                f"notion:{source.database_id}", "Notion sources are not supported yet"
            )
    raise AssertionError(f"Unknown source config: {source!r}")


def _build_sources(configs: Sequence[SourceConfig]) -> list[Source]:
    sources: list[Source] = []
    for source in configs:
        try:
            sources.append(build_source(source))
        except Exception as exc:
            name = getattr(source, "name", None) or source.type
            sources.append(_UnavailableSource(name, str(exc) or type(exc).__name__))
    return sources


async def _fetch(source: Source, timeout_s: float) -> tuple[SourceStatus, list[RawJob]]:
    try:
        jobs = await asyncio.wait_for(source.fetch(), timeout_s)
    except TimeoutError:
        error = f"timed out after {timeout_s:g}s"
        return SourceStatus(name=source.name, ok=False, error=error, fetched=0), []
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        return SourceStatus(name=source.name, ok=False, error=error, fetched=0), []
    row_errors: list[str] = getattr(source, "errors", [])
    status = SourceStatus(
        name=source.name,
        ok=True,
        error="; ".join(row_errors) or None,
        fetched=len(jobs),
        discarded_rows=getattr(source, "discarded_rows", None),
    )
    return status, jobs


def _record(raw: RawJob, now: str) -> JobRecord:
    description = None if raw.missing_description else raw.description
    return JobRecord(
        fingerprint=fingerprint(raw.company, raw.title),
        company=raw.company.strip(),
        title=raw.title.strip(),
        location=raw.location,
        modality=raw.modality,
        description=description,
        text_hash=text_hash(description) if description else None,
        url=raw.url,
        posted_at=raw.posted_at,
        applications_count=raw.applications_count,
        salary_min=raw.salary_min,
        salary_max=raw.salary_max,
        salary_currency=raw.salary_currency,
        salary_period=raw.salary_period,
        first_seen=now,
        last_seen=now,
    )


def _collapse_country_variants(raw_jobs: list[RawJob]) -> list[list[RawJob]]:
    """One source often posts the same role once per country: keep one job, all locations."""
    groups: dict[tuple[str, str, str], list[RawJob]] = {}
    for raw in raw_jobs:
        key = (raw.source, normalize_company(raw.company), normalize_title(raw.title))
        groups.setdefault(key, []).append(raw)
    return list(groups.values())


def _ingest(
    conn: sqlite3.Connection, raw_jobs: list[RawJob], now: str, links: list[OfferLink]
) -> int:
    new: set[str] = set()
    for variants in _collapse_country_variants(raw_jobs):
        locations = list(dict.fromkeys(raw.location for raw in variants if raw.location))
        head = variants[0].model_copy(update={"location": "; ".join(locations) or None})
        job = extract(_record(head, now))
        if job.fingerprint not in new and not job_exists(conn, job.fingerprint):
            new.add(job.fingerprint)
        upsert_job(conn, job, now)
        for raw in variants:
            links.append(
                OfferLink(
                    fingerprint=job.fingerprint, source=raw.source, external_id=raw.external_id
                )
            )
            add_job_source(conn, job.fingerprint, raw.source, raw.external_id, raw.url)
    conn.commit()
    return len(new)


async def _match_all(
    conn: sqlite3.Connection,
    jobs: list[JobRecord],
    config: Config,
    profile: Profile,
    provider: LLMProvider,
    profile_version: str,
    result: RunResult,
    now: str,
) -> None:
    price = config.pricing[config.model]
    semaphore = asyncio.Semaphore(config.match_concurrency)

    def spend(usage: Usage) -> None:
        result.tokens_in += usage.tokens_in
        result.tokens_out += usage.tokens_out
        result.cost_usd += cost_usd(usage, price)

    async def match_one(job: JobRecord) -> RunMatch | None:
        assert job.text_hash is not None
        async with semaphore:
            cached = get_cached_match(
                conn,
                job.fingerprint,
                job.text_hash,
                profile_version,
                PROMPT_VERSION,
                config.model,
                config.provider,
            )
            if cached is not None:
                return RunMatch(job=job, result=cached)
            if result.cost_usd >= config.max_cost_per_run_usd:
                result.cost_cap_reached = True
                return None
            try:
                match, usage = await provider.match(profile.profile, profile.preferences, job)
            except LLMOutputError as exc:
                spend(exc.usage)
                result.failed_count += 1
                result.unscored.append(
                    Unscored(fingerprint=job.fingerprint, kind="failed", reasons=[str(exc)])
                )
                return None
            except anthropic.APIError as exc:
                result.failed_count += 1
                reason = str(exc) or type(exc).__name__
                result.unscored.append(
                    Unscored(fingerprint=job.fingerprint, kind="failed", reasons=[reason])
                )
                return None
            except openai.APIError as exc:
                result.failed_count += 1
                reason = str(exc) or type(exc).__name__
                result.unscored.append(
                    Unscored(fingerprint=job.fingerprint, kind="failed", reasons=[reason])
                )
                return None
            spend(usage)
            save_match(
                conn,
                job.fingerprint,
                job.text_hash,
                profile_version,
                PROMPT_VERSION,
                config.model,
                config.provider,
                match,
                usage.tokens_in,
                usage.tokens_out,
                now,
            )
            conn.commit()
            return RunMatch(job=job, result=match)

    # Wait for every task before failing: no match may keep writing after the run closes.
    outcomes = await asyncio.gather(*(match_one(job) for job in jobs), return_exceptions=True)
    errors = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    result.matches = sorted(
        (outcome for outcome in outcomes if isinstance(outcome, RunMatch)),
        key=lambda m: -m.result.score,
    )
    if errors:
        raise errors[0]
    result.matched_count = len(result.matches)
    for run_match in result.matches:
        record_run_job(conn, result.run_id, run_match.job.fingerprint, "matched", [])
    conn.commit()


async def _kit_all(
    conn: sqlite3.Connection,
    config: Config,
    profile: Profile,
    provider: LLMProvider,
    profile_version: str,
    result: RunResult,
    pending: list[RunMatch],
    now: str,
) -> None:
    if not profile.cv_variants:
        return
    price = config.pricing[config.model]

    def spend(usage: Usage) -> None:
        cost = cost_usd(usage, price)
        result.tokens_in += usage.tokens_in
        result.tokens_out += usage.tokens_out
        result.cost_usd += cost
        result.kit_cost_usd += cost
        if result.cost_usd >= config.max_cost_per_run_usd:
            result.cost_cap_reached = True

    async def kit_one(run_match: RunMatch) -> None:
        job = run_match.job
        assert job.text_hash is not None
        cached = get_cached_kit(
            conn, job.fingerprint, job.text_hash, profile_version, KIT_PROMPT_VERSION
        )
        if cached is not None:
            run_match.kit = cached
            return
        if result.cost_usd >= config.max_cost_per_run_usd:
            result.cost_cap_reached = True
            return
        try:
            kit, usage = await provider.kit(profile.profile, profile.cv_variants, job)
        except LLMOutputError as exc:
            spend(exc.usage)
            return
        except (anthropic.APIError, openai.APIError):
            return
        spend(usage)
        save_kit(
            conn,
            job.fingerprint,
            job.text_hash,
            profile_version,
            KIT_PROMPT_VERSION,
            kit,
            usage.tokens_in,
            usage.tokens_out,
            now,
        )
        conn.commit()
        run_match.kit = kit

    strong = [
        run_match
        for run_match in result.matches
        if run_match.result.score >= config.kit_threshold
        and run_match.result.remote_eligible != "no"
    ]
    # One at a time: each budget check must see the cost of the kit before it.
    for run_match in strong:
        await kit_one(run_match)
    for run_match in pending:
        await kit_one(run_match)
        if run_match.kit is not None:
            result.matches.append(run_match)
    result.matches.sort(key=lambda m: -m.result.score)


async def _execute(
    conn: sqlite3.Connection,
    config: Config,
    profile: Profile,
    result: RunResult,
    *,
    provider: LLMProvider | None,
    sources: Sequence[Source],
    profile_version: str,
    dry_run: bool,
    max_matches: int,
    now: str,
) -> None:
    fetched = await asyncio.gather(*(_fetch(source, config.source_timeout_s) for source in sources))
    result.sources = [status for status, _ in fetched]
    all_jobs = [job for _, jobs in fetched for job in jobs]
    result.new_count = _ingest(conn, all_jobs, now, result.links)

    # A failed source did not refresh last_seen for its jobs: closing now would close live offers.
    if all(status.ok for status in result.sources):
        before = (datetime.fromisoformat(now) - timedelta(days=config.close_after_days)).isoformat(
            timespec="seconds"
        )
        result.closed_count = close_stale_jobs(conn, before)
        result.closed_count += close_orphan_jobs(conn)
    conn.commit()

    selected = open_jobs_without_match(
        conn, profile_version, PROMPT_VERSION, config.model, config.provider
    )
    with_description = [job for job in selected if job.description and job.text_hash]
    missing_description = [job for job in selected if not job.description or not job.text_hash]
    result.missing_description_count = len(missing_description)
    result.unscored.extend(
        Unscored(fingerprint=job.fingerprint, kind="missing_description")
        for job in missing_description
    )

    kept, prefiltered_out = prefilter(
        with_description,
        profile.preferences,
        profile_stack=profile.profile.stack,
        today=datetime.fromisoformat(now).date(),
    )
    top, ranked_out = rank(
        kept,
        profile.profile,
        max_matches,
        profile.preferences,
        max_applications=config.max_applications,
    )
    result.discards = prefiltered_out + ranked_out
    result.discarded_count = len(result.discards)
    for discard in result.discards:
        record_run_job(conn, result.run_id, discard.fingerprint, discard.stage, discard.reasons)
    conn.commit()

    if dry_run:
        return
    kit_profile_version = kit_version(profile_version, profile.cv_variants)
    pending = (
        [
            RunMatch(job=job, result=match)
            for job, match in strong_matches_without_kit(
                conn,
                profile_version,
                PROMPT_VERSION,
                config.model,
                config.provider,
                KIT_PROMPT_VERSION,
                config.kit_threshold,
                kit_profile_version,
            )
        ]
        if profile.cv_variants
        else []
    )
    if not top and not pending:
        return
    if provider is None:
        provider = make_provider(config)
    if top:
        await _match_all(conn, top, config, profile, provider, profile_version, result, now)
    await _kit_all(conn, config, profile, provider, kit_profile_version, result, pending, now)
    known = {(link.source, link.external_id) for link in result.links}
    result.links.extend(
        link
        for link in job_source_links(conn, [m.job.fingerprint for m in result.matches])
        if (link.source, link.external_id) not in known
    )


def _stats(result: RunResult, dry_run: bool) -> dict[str, object]:
    return {
        "dry_run": dry_run,
        "sources_ok": sum(source.ok for source in result.sources),
        "sources_failed": sum(not source.ok for source in result.sources),
        "new": result.new_count,
        "closed": result.closed_count,
        "missing_description": result.missing_description_count,
        "discarded": dict(Counter(discard.stage for discard in result.discards)),
        "matched": result.matched_count,
        "kits": sum(match.kit is not None for match in result.matches),
        "failed": result.failed_count,
        "cost_cap_reached": result.cost_cap_reached,
    }


async def run(
    config: Config,
    profile: Profile,
    *,
    provider: LLMProvider | None = None,
    sources: Sequence[Source] | None = None,
    conn: sqlite3.Connection | None = None,
    profile_version: str | None = None,
    dry_run: bool = False,
    max_matches: int | None = None,
    now: str | None = None,
) -> RunResult:
    if not dry_run and config.model not in config.pricing:
        raise ValueError(pricing_error_message(config.model))
    started_at = now or _utc_now()
    own_conn = conn is None
    db = conn if conn is not None else connect(db_path())
    try:
        migrate(db)
        result = RunResult(run_id=start_run(db, started_at), started_at=started_at)
        db.commit()
        status = "failed"
        try:
            await _execute(
                db,
                config,
                profile,
                result,
                provider=provider,
                sources=sources if sources is not None else _build_sources(config.sources),
                profile_version=profile_version or read_profile_version(profile),
                dry_run=dry_run,
                max_matches=config.max_matches_per_run if max_matches is None else max_matches,
                now=started_at,
            )
            status = "finished"
        finally:
            result.finished_at = _utc_now()
            finish_run(
                db,
                result.run_id,
                result.finished_at,
                status,
                _stats(result, dry_run),
                result.tokens_in,
                result.tokens_out,
                result.cost_usd,
                result.kit_cost_usd,
            )
            db.commit()
        return result
    finally:
        if own_conn:
            db.close()
