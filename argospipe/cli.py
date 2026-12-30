import asyncio
import re
import sqlite3
import statistics
import sys
import webbrowser
from contextlib import closing
from datetime import UTC, date, datetime
from enum import StrEnum
from importlib.metadata import version as package_version
from os.path import expanduser
from pathlib import Path
from typing import Annotated, Any, cast

import anthropic
import httpx
import openai
import typer
import yaml
from pypdf.errors import PdfReadError
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from typer._click.exceptions import BadOptionUsage, UsageError

from argospipe import jsonout, notify, pipeline, sarto
from argospipe import schedule as scheduler
from argospipe.answers import load_answers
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
    answers_path,
    config_path,
    data_dir,
    db_path,
    kit_version,
    load_config,
    load_profile,
    profile_path,
    profile_version,
    reports_dir,
    save_config,
)
from argospipe.core.models import JobRecord, RunMatch, RunResult
from argospipe.credentials import PROVIDER_ENV, get_api_key
from argospipe.db import connect, migrate
from argospipe.db.repo import (
    JobIdError,
    applied_minutes,
    fill_cost_total,
    get_job,
    get_job_status,
    inbox_matches,
    job_source_links,
    job_statuses,
    latest_open_matches,
    latest_run,
    resolve_job_id,
    run_cost_totals,
    run_matched_fingerprints,
    set_job_status,
    status_counts,
)
from argospipe.eval import EvalResult, load_pairs, run_eval
from argospipe.eval_sample import eval_threshold_from_profile, sample_pairs_to_file
from argospipe.init_wizard import init_command
from argospipe.llm.common import (
    KIT_PROMPT_VERSION,
    PROMPT_VERSION,
    LLMOutputError,
    require_model_pricing,
)
from argospipe.llm.factory import make_provider
from argospipe.llm.provider import LLMProvider, Usage, cost_usd
from argospipe.output.notion import NotionWritebackError, writeback
from argospipe.profile_import import import_profile
from argospipe.report.render import render
from argospipe.serve import DEFAULT_PORT, default_context, load_or_create_token, make_server
from argospipe.sources.detect import UnsupportedURLError, detect
from argospipe.sources.notion_setup import (
    DuplicateNotionSourceError,
    NotionDatabaseIdError,
    add_notion_source,
)


class JobStatus(StrEnum):
    applied = "applied"
    interview = "interview"
    discarded = "discarded"


app = typer.Typer(help="Find job offers, filter them, and match them against your CV.")
profile_app = typer.Typer(help="Manage your profile.")
sources_app = typer.Typer(help="Manage job sources.")
app.add_typer(profile_app, name="profile")
app.add_typer(sources_app, name="sources")
eval_app = typer.Typer(
    help="Compare models against your own scores: agreement and cost.",
    invoke_without_command=True,
)
app.add_typer(eval_app, name="eval")


def entrypoint() -> int | None:
    if "--json" not in sys.argv[1:]:
        app()
        return None

    try:
        return cast(int | None, app(standalone_mode=False))
    except UsageError as exc:
        field = None
        if isinstance(exc, typer.BadParameter) and exc.param is not None:
            field = exc.param.name
        elif isinstance(exc, BadOptionUsage):
            field = exc.option_name.lstrip("-").replace("-", "_")
        jsonout.failure(exc.format_message(), field=field)
        return exc.exit_code
    except Exception:
        jsonout.failure("Could not complete the command.")
        return 1


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"argospipe {package_version('argospipe')}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Find job offers, filter them, and match them against your CV."""


@profile_app.command("import")
def profile_import(
    cv: Annotated[Path, typer.Argument(help="CV file (PDF or text).")],
    force: Annotated[bool, typer.Option("--force", help="Overwrite profile.yaml.")] = False,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Model to use (provider from config)."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Extract your profile from a CV into profile.yaml."""
    out_path = profile_path()
    if out_path.exists() and not force:
        raise _command_error(
            f"Profile already exists: {out_path}. Use --force to overwrite it.",
            json_output,
            file=str(out_path),
        )
    try:
        config = load_config() if config_path().exists() else Config()
        if not get_api_key(config.provider):
            raise _command_error(
                f"An API key for {config.provider} is required to import a profile. "
                f"Set {PROVIDER_ENV[config.provider]}, run `argospipe init`.",
                json_output,
            )
        selected_model = model or config.model
        provider_config = config.model_copy(update={"model": selected_model})
        price = config.pricing.get(selected_model)
        usage: Usage | None = None

        def record_usage(value: Usage) -> None:
            nonlocal usage
            usage = value

        warnings: list[str] = []
        profile = asyncio.run(
            import_profile(
                cv,
                make_provider(provider_config),
                out_path,
                force,
                record_usage,
                on_warning=warnings.append,
            )
        )
    except (
        OSError,
        ValueError,
        PdfReadError,
        anthropic.APIError,
        openai.APIError,
        LLMOutputError,
    ) as exc:
        message = (
            "Could not import the profile." if json_output else f"Profile import failed: {exc}"
        )
        raise _command_error(message, json_output, file=str(cv)) from exc
    except yaml.YAMLError as exc:
        if not json_output:
            raise
        raise _command_error("Could not load the config.", json_output) from exc

    if json_output:
        jsonout.success(
            warnings,
            profile_path=str(out_path),
            profile=profile.profile.model_dump(mode="json"),
            usage=(
                {
                    **usage.model_dump(mode="json"),
                    "cost_usd": cost_usd(usage, price) if price else None,
                }
                if usage is not None
                else None
            ),
        )
        return

    console = Console()
    console.print(f"Profile saved to {out_path}")
    summary = Table(title="Extracted profile", show_header=False)
    summary.add_column("Field")
    summary.add_column("Value")
    for field, value in profile.profile.model_dump().items():
        summary.add_row(
            field.replace("_", " ").title(),
            ", ".join(value) if isinstance(value, list) else ("—" if value is None else str(value)),
        )
    console.print(summary)
    if usage is not None:
        cost = (
            f"${cost_usd(usage, price):.6f}"
            if price is not None
            else "unavailable (no price for model)"
        )
        console.print(f"Tokens: {usage.tokens_in} input, {usage.tokens_out} output. Cost: {cost}")
    for warning in warnings:
        typer.echo(f"Warning: {warning}", err=True)
    console.print("Edit profile.yaml to fill in preferences by hand.")


def _command_error(
    message: str, json_output: bool, *, field: str | None = None, file: str | None = None
) -> typer.Exit:
    if json_output:
        jsonout.failure(message, field=field, file=file)
    else:
        typer.echo(message, err=True)
    return typer.Exit(1)


def _require_setup(json_output: bool = False) -> None:
    if not profile_path().exists():
        raise _command_error(
            f"No profile found at {profile_path()}. Run `argospipe profile import <cv>` first.",
            json_output,
            file=str(profile_path()),
        )
    if not config_path().exists():
        raise _command_error(
            f"No config found at {config_path()}. Run `argospipe sources add <url>` first.",
            json_output,
            file=str(config_path()),
        )


def _load_profile(config: Config) -> tuple[Profile, list[str]]:
    return sarto.resolve_cvs(load_profile(), config)


def _print_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        typer.echo(f"Warning: {warning}", err=True)


def _load_inbox_setup(json_output: bool) -> tuple[Config, Profile, list[str]]:
    _require_setup(json_output)
    file = config_path()
    try:
        config = load_config()
        file = profile_path()
        profile, warnings = _load_profile(config)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise _command_error(f"Could not load {file.name}.", json_output, file=str(file)) from exc
    return config, profile, warnings


def execute_run(
    dry_run: bool = False,
    json_output: bool = False,
    max_matches: int | None = None,
    no_open: bool = False,
    notion_writeback: bool = False,
    show_all: bool = False,
) -> None:
    if json_output and notion_writeback:
        jsonout.failure(
            "--notion-writeback cannot be used with --json.", field="--notion-writeback"
        )
        raise typer.Exit(2)
    if not json_output:
        _require_setup()
    try:
        if json_output:
            config, profile, warnings = _load_inbox_setup(json_output)
        else:
            config = load_config()
            profile, warnings = _load_profile(config)
            _print_warnings(warnings)
        api_key = None if dry_run else get_api_key(config.provider)
        if not dry_run and not api_key:
            raise _command_error(
                f"An API key for {config.provider} is required to match offers. "
                f"Set {PROVIDER_ENV[config.provider]}, run `argospipe init`, or use --dry-run.",
                json_output,
            )
        result = asyncio.run(
            pipeline.run(config, profile, dry_run=dry_run, max_matches=max_matches)
        )
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        anthropic.AnthropicError,
        openai.OpenAIError,
    ) as exc:
        message = "Could not complete the run." if json_output else f"Run failed: {exc}"
        raise _command_error(message, json_output) from exc

    threshold = profile.preferences.threshold
    if not json_output:
        _print_run_summary(result, threshold, dry_run)

    if json_output and api_key:
        for item in result.unscored:
            item.reasons = [reason.replace(api_key, "[redacted]") for reason in item.reasons]
        for source_status in result.sources:
            if source_status.error:
                source_status.error = source_status.error.replace(api_key, "[redacted]")

    try:
        report_path, _ = _write_report(
            config, profile, result, _report_filename_stem(result.started_at), show_all
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        if not json_output:
            raise
        raise _command_error("Could not write the report.", json_output) from exc
    notify_warnings = [] if dry_run else _notify_new_matches(config, profile)
    if json_output:
        warnings = warnings + notify_warnings
        jsonout.success(warnings, report_path=str(report_path), **result.model_dump(mode="json"))
        return
    _announce_report(report_path, no_open)
    _print_warnings(notify_warnings)

    if notion_writeback and dry_run:
        typer.echo("Notion writeback is skipped on dry runs.")
    if notion_writeback and not dry_run:
        notion_sources = [
            source for source in config.sources if isinstance(source, NotionSourceConfig)
        ]
        if not notion_sources:
            typer.echo(
                "Warning: --notion-writeback was set but no Notion sources are configured.",
                err=True,
            )
        for source in notion_sources:
            try:
                wb = asyncio.run(
                    writeback(result, source, threshold=threshold),
                )
            except NotionWritebackError as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(1) from exc
            except ValueError as exc:
                typer.echo(f"Notion writeback failed: {exc}", err=True)
                raise typer.Exit(1) from exc
            except httpx.HTTPError as exc:
                typer.echo(f"Notion writeback failed: {exc}", err=True)
                raise typer.Exit(1) from exc
            typer.echo(
                f"Notion {source.database_id}: "
                f"updated {len(wb.updated)}, "
                f"skipped {len(wb.unchanged)}, "
                f"errors {len(wb.errors)}"
            )
            for error in wb.errors:
                typer.echo(error, err=True)


def _latest_matches(conn: sqlite3.Connection, config: Config, profile: Profile) -> list[RunMatch]:
    version = profile_version(profile)
    return latest_open_matches(
        conn,
        version,
        PROMPT_VERSION,
        config.model,
        config.provider,
        kit_version(version, profile.cv_variants),
        KIT_PROMPT_VERSION,
    )


def _select_inbox(
    conn: sqlite3.Connection,
    latest: list[RunMatch],
    profile: Profile,
    today: date,
    show_all: bool = False,
) -> list[RunMatch]:
    return inbox_matches(
        conn,
        latest,
        threshold=profile.preferences.threshold,
        max_age_days=profile.preferences.max_age_days,
        today=today,
        show_all=show_all,
    )


def _write_report(
    config: Config, profile: Profile, run_result: RunResult | None, stem: str, show_all: bool
) -> tuple[Path, int]:
    """Render the inbox plus the run's own below-threshold and ineligible matches.

    Without a run result (the `report` command) the latest stored run provides them.
    """
    threshold = profile.preferences.threshold
    now = datetime.now(UTC)
    conn = connect(db_path())
    try:
        migrate(conn)
        latest = _latest_matches(conn, config, profile)
        inbox = _select_inbox(conn, latest, profile, now.date(), show_all)
        result = (
            run_result
            or latest_run(conn)
            or RunResult(run_id=0, started_at=now.isoformat(timespec="seconds"))
        )
        new = run_matched_fingerprints(conn, result.run_id)
        run_matches = (
            run_result.matches
            if run_result
            else [match for match in latest if match.job.fingerprint in new]
        )
        matches = inbox + [
            match
            for match in run_matches
            if match.result.score < threshold or match.result.remote_eligible == "no"
        ]
        links = job_source_links(conn, [match.job.fingerprint for match in matches])
        statuses = job_statuses(conn)
    finally:
        conn.close()
    path = render(
        result.model_copy(update={"matches": matches, "links": result.links + links}),
        reports_dir() / f"{stem}.html",
        threshold=threshold,
        statuses=statuses,
        show_all=show_all,
        new=new,
    )
    return path, len(inbox)


def _notify_new_matches(config: Config, profile: Profile) -> list[str]:
    """Mail the inbox offers not notified before. A failure never fails the run."""
    if config.notify is None:
        return []
    min_score = config.notify.min_score
    try:
        with closing(connect(db_path())) as conn:
            migrate(conn)
            matches = inbox_matches(
                conn,
                _latest_matches(conn, config, profile),
                threshold=profile.preferences.threshold if min_score is None else min_score,
                max_age_days=profile.preferences.max_age_days,
                today=datetime.now(UTC).date(),
            )
            warning = notify.notify_new(conn, config.notify, matches)
    except (OSError, ValueError, sqlite3.Error) as exc:
        warning = f"Notification failed: {type(exc).__name__}."
    return [warning] if warning else []


def _announce_report(path: Path, no_open: bool) -> None:
    typer.echo(f"Report: {path}")
    if not no_open:
        webbrowser.open(path.as_uri())


def _report_filename_stem(started_at: str) -> str:
    dt = datetime.fromisoformat(started_at)
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt.strftime("%Y%m%d-%H%M%SZ")


@app.command()
def run(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Skip the LLM.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    max_matches: Annotated[
        int | None, typer.Option("--max-matches", help="Cap LLM matches.")
    ] = None,
    no_open: Annotated[bool, typer.Option("--no-open", help="Do not open the report.")] = False,
    notion_writeback: Annotated[
        bool, typer.Option("--notion-writeback", help="Write score and reasons back to Notion.")
    ] = False,
    show_all: Annotated[
        bool, typer.Option("--all", help="Show applied and discarded offers in the report.")
    ] = False,
) -> None:
    """Read your sources, match new offers, and open the report."""
    execute_run(
        dry_run=dry_run,
        json_output=json_output,
        max_matches=max_matches,
        no_open=no_open,
        notion_writeback=notion_writeback,
        show_all=show_all,
    )


@app.command()
def report(
    show_all: Annotated[
        bool, typer.Option("--all", help="Show applied and discarded offers.")
    ] = False,
    no_open: Annotated[bool, typer.Option("--no-open", help="Do not open the report.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Open the inbox of open matches. No sources, no LLM."""
    if not json_output:
        _require_setup()
    try:
        if json_output:
            config, profile, warnings = _load_inbox_setup(json_output)
        else:
            config = load_config()
            profile, warnings = _load_profile(config)
            _print_warnings(warnings)
        path, count = _write_report(
            config,
            profile,
            None,
            _report_filename_stem(datetime.now(UTC).isoformat()),
            show_all,
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        message = "Could not write the report." if json_output else f"Report failed: {exc}"
        raise _command_error(message, json_output) from exc
    if json_output:
        jsonout.success(warnings, report_path=str(path), count=count)
    else:
        _announce_report(path, no_open)


def _cv_details(profile: Profile, variant: str, lang: str | None) -> dict[str, object] | None:
    files = profile.cv_files.get(variant)
    if files is None:
        return None
    cv_path = profile.cv_path(variant, lang)
    path = expanduser(cv_path) if cv_path is not None else None
    return {
        "variant": variant,
        "langs": sorted(files) if isinstance(files, dict) else [],
        "path": path,
        "exists": path is not None and Path(path).is_file(),
    }


def _job_entry(
    conn: sqlite3.Connection,
    profile: Profile,
    job: JobRecord,
    match: RunMatch | None,
    *,
    include_description: bool = False,
) -> dict[str, object]:
    kit = match.kit if match else None
    excluded = {"text_hash"} if include_description else {"description", "text_hash"}
    return {
        "id": job.fingerprint,
        "job": job.model_dump(mode="json", exclude=excluded),
        "result": match.result.model_dump(mode="json") if match else None,
        "kit": kit.model_dump(mode="json") if kit else None,
        "cv": _cv_details(profile, kit.cv_variant, job.lang) if kit else None,
        "status": get_job_status(conn, job.fingerprint),
    }


@app.command()
def inbox(
    json_output: Annotated[bool, typer.Option("--json", help="Print the inbox as JSON.")] = False,
    show_all: Annotated[
        bool, typer.Option("--all", help="Show applied and discarded offers.")
    ] = False,
    limit: Annotated[
        int | None, typer.Option("--limit", min=0, help="Maximum number of offers to show.")
    ] = None,
) -> None:
    """List offers in the inbox."""
    config, profile, warnings = _load_inbox_setup(json_output)
    try:
        with closing(connect(db_path())) as conn:
            migrate(conn)
            latest = _latest_matches(conn, config, profile)
            matches = _select_inbox(conn, latest, profile, datetime.now(UTC).date(), show_all)[
                :limit
            ]
            entries = (
                [_job_entry(conn, profile, match.job, match) for match in matches]
                if json_output
                else []
            )
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise _command_error("Could not read the inbox database.", json_output) from exc
    if json_output:
        jsonout.success(
            warnings,
            threshold=profile.preferences.threshold,
            count=len(matches),
            jobs=entries,
        )
        return
    _print_warnings(warnings)
    table = Table("ID", "Score", "Company", "Title")
    for match in matches:
        table.add_row(
            match.job.fingerprint[:8],
            str(match.result.score),
            escape(match.job.company),
            escape(match.job.title),
        )
    Console().print(table)


@app.command()
def job(
    job_id: Annotated[str, typer.Argument(help="Job id shown in the inbox (prefix is enough).")],
    json_output: Annotated[bool, typer.Option("--json", help="Print the offer as JSON.")] = False,
) -> None:
    """Show a stored offer, including its full description."""
    entry = None
    try:
        with closing(connect(db_path())) as conn:
            migrate(conn)
            fingerprint = resolve_job_id(conn, job_id)
            offer = get_job(conn, fingerprint)
            if offer is None:
                raise JobIdError(f"No job matches id {job_id!r}.")
            config, profile, warnings = _load_inbox_setup(json_output)
            latest = _latest_matches(conn, config, profile) if offer.status == "open" else []
            match = next((item for item in latest if item.job.fingerprint == fingerprint), None)
            if json_output:
                entry = _job_entry(conn, profile, offer, match, include_description=True)
                entry["sources"] = [
                    link.model_dump(exclude={"fingerprint"})
                    for link in job_source_links(conn, [fingerprint])
                ]
                entry["in_inbox"] = match is not None and any(
                    item.job.fingerprint == fingerprint
                    for item in _select_inbox(conn, latest, profile, datetime.now(UTC).date())
                )
    except JobIdError as exc:
        raise _command_error(str(exc), json_output, field="job_id") from exc
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise _command_error("Could not read the offer database.", json_output) from exc

    if offer.description is None:
        warnings.append("This offer has no description.")
    if entry is not None:
        jsonout.success(warnings, **entry)
        return

    _print_warnings(warnings)
    typer.echo(f"{offer.title} · {offer.company}")
    typer.echo(f"ID: {offer.fingerprint}")
    for label, value in (
        ("Status", offer.status),
        ("Score", match.result.score if match else None),
        ("URL", offer.url),
        ("Location", offer.location),
        ("Modality", offer.modality),
        ("Seniority", offer.seniority),
        ("Language", offer.lang),
        ("Stack", ", ".join(offer.stack)),
    ):
        if value is not None and value != "":
            typer.echo(f"{label}: {value}")
    if offer.description is not None:
        typer.echo(f"\n{offer.description}")


@app.command()
def mark(
    job_id: Annotated[str, typer.Argument(help="Job id shown in the report (prefix is enough).")],
    status: Annotated[
        JobStatus, typer.Argument(help="applied, interview or discarded.", case_sensitive=False)
    ],
    note: Annotated[str | None, typer.Option("--note", help="Free-text note.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Mark an offer as applied, interview or discarded."""
    try:
        with closing(connect(db_path())) as conn:
            migrate(conn)
            fingerprint = resolve_job_id(conn, job_id)
            set_job_status(conn, fingerprint, status.value, note, datetime.now(UTC).isoformat())
            conn.commit()
    except JobIdError as exc:
        raise _command_error(str(exc), json_output, field="job_id") from exc
    except (OSError, sqlite3.Error) as exc:
        if not json_output:
            raise
        raise _command_error("Could not update the offer database.", json_output) from exc
    if json_output:
        jsonout.success([], id=fingerprint, status=status.value, note=note)
    else:
        typer.echo(f"Marked {fingerprint[:8]} as {status.value}.")


@app.command()
def stats(
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Show run count and LLM cost, split into matching and application kits."""
    try:
        with closing(connect(db_path())) as conn:
            migrate(conn)
            runs, matching_cost, kit_cost = run_cost_totals(conn)
            fill_cost = fill_cost_total(conn)
            counts = status_counts(conn)
            minutes = applied_minutes(conn)
    except (OSError, ValueError, sqlite3.Error) as exc:
        if not json_output:
            raise
        raise _command_error("Could not read statistics from the database.", json_output) from exc
    if json_output:
        jsonout.success(
            [],
            runs=runs,
            matching_cost_usd=matching_cost,
            kit_cost_usd=kit_cost,
            fill_cost_usd=fill_cost,
            applied=counts.get("applied", 0),
            interviews=counts.get("interview", 0),
            discarded=counts.get("discarded", 0),
            minutes_per_application_median=statistics.median(minutes) if minutes else None,
            applications_timed=len(minutes),
        )
        return
    typer.echo(f"Runs: {runs}")
    typer.echo(f"Matching cost: ${matching_cost:.4f}")
    typer.echo(f"Kit cost: ${kit_cost:.4f}")
    typer.echo(f"Fill cost: ${fill_cost:.4f}")
    typer.echo(f"Applied: {counts.get('applied', 0)}")
    typer.echo(f"Interviews: {counts.get('interview', 0)}")
    if minutes:
        typer.echo(
            f"Minutes per application: {statistics.median(minutes):.1f} (median of {len(minutes)})"
        )


@app.command()
def serve(
    port: Annotated[int, typer.Option("--port", help="Local port.")] = DEFAULT_PORT,
    rotate_token: Annotated[
        bool, typer.Option("--rotate-token", help="Make a new token. Re-pair the extension.")
    ] = False,
) -> None:
    """Run the local API for the browser extension, on 127.0.0.1 only."""
    _require_setup()
    try:
        config = load_config()
        profile, warnings = _load_profile(config)
        _print_warnings(warnings)
        load_answers()
    except (OSError, ValueError) as exc:
        typer.echo(f"Serve failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    token = load_or_create_token(rotate=rotate_token)
    try:
        server = make_server(default_context(token, config, profile), port)
    except OSError as exc:
        typer.echo(f"Cannot listen on 127.0.0.1:{port}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Listening on http://127.0.0.1:{port}")
    typer.echo(f"Token for the extension: {token}")
    typer.echo(f"Answers file: {answers_path()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@app.command()
def init(
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing files.")] = False,
) -> None:
    """Interactive setup: CV, profile, preferences, API key, and sources."""
    init_command(force=force)


def _print_run_summary(result: RunResult, threshold: int, dry_run: bool) -> None:
    console = Console()
    sources = Table("Source", "Status", "Fetched", title=f"Run {result.run_id}")
    for source in result.sources:
        status = "ok" if source.ok else f"[red]failed[/red]: {escape(source.error or '')}"
        sources.add_row(escape(source.name), status, str(source.fetched))
    console.print(sources)
    for source in result.sources:
        if source.ok and source.error:
            warning = escape(f"{source.name}: {source.error}")
            console.print(f"[yellow]Warning:[/yellow] {warning}", soft_wrap=True)

    failed_sources = [source.name for source in result.sources if not source.ok]
    if failed_sources:
        console.print(f"[red]Failed sources:[/red] {escape(', '.join(failed_sources))}")
    console.print(
        f"New: {result.new_count} · Closed: {result.closed_count} · "
        f"Discarded: {result.discarded_count} · "
        f"Missing description: {result.missing_description_count} · "
        f"Matched: {result.matched_count} · Failed: {result.failed_count}"
    )
    recommended = [match for match in result.matches if match.result.score >= threshold]
    if recommended:
        table = Table("Score", "Title", "Company", "Summary", title="Recommended")
        for match in recommended:
            table.add_row(
                str(match.result.score),
                escape(match.job.title),
                escape(match.job.company),
                escape(match.result.summary),
            )
        console.print(table)
    if dry_run:
        console.print("Dry run: no LLM calls.")
    console.print(
        f"Tokens: {result.tokens_in} input, {result.tokens_out} output. "
        f"Cost: ${result.cost_usd:.4f}"
    )
    if result.cost_cap_reached:
        console.print("[yellow]Cost cap reached: matching stopped early.[/yellow]")


@sources_app.command("add")
def sources_add(
    url: Annotated[str, typer.Argument(help="Careers URL for a supported ATS.")],
    name: Annotated[str | None, typer.Option("--name", help="Company name.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Add a Greenhouse, Lever, Ashby, BambooHR, or Recruitee job board."""
    try:
        ats, slug = detect(url)
    except UnsupportedURLError as exc:
        raise _command_error(str(exc), json_output, field="url") from exc

    path = config_path()
    try:
        config = load_config(path) if path.exists() else Config()
        if any(
            isinstance(source, AtsSourceConfig) and source.ats == ats and source.slug == slug
            for source in config.sources
        ):
            raise _command_error(
                f"Source already configured: {ats}/{slug}", json_output, field="url"
            )

        new_source = AtsSourceConfig(ats=ats, slug=slug, name=name)
        config.sources.append(new_source)
        save_config(config, path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        if not json_output:
            raise
        raise _command_error("Could not update the config.", json_output, file=str(path)) from exc
    if json_output:
        jsonout.success([], source=new_source.model_dump(mode="json"))
    else:
        typer.echo(f"Added {name or slug} ({ats}: {slug}).")


@sources_app.command("add-notion")
def sources_add_notion(
    database: Annotated[str, typer.Argument(help="Notion database id or URL containing the id.")],
) -> None:
    """Add a Notion database as a job source."""
    path = config_path()
    config = load_config(path) if path.exists() else Config()
    try:
        database_id = add_notion_source(config, database, prompt=typer.prompt)
    except NotionDatabaseIdError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    except DuplicateNotionSourceError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    save_config(config, path)
    typer.echo(f"Added Notion database {database_id}.")


@sources_app.command("list")
def sources_list(
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """List configured sources."""
    path = config_path()
    try:
        config = load_config(path) if path.exists() else Config()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        if not json_output:
            raise
        raise _command_error("Could not load the config.", json_output, file=str(path)) from exc
    if json_output:
        jsonout.success([], sources=[source.model_dump(mode="json") for source in config.sources])
        return
    if not config.sources:
        typer.echo("No sources configured.")
        return

    table = Table("Type", "Identifier", "Name")
    for source in config.sources:
        if isinstance(source, AtsSourceConfig):
            table.add_row(source.ats, source.slug, source.name or "—")
        elif isinstance(source, FileSourceConfig):
            table.add_row("file", str(source.path), "—")
        elif isinstance(source, NotionSourceConfig):
            table.add_row("notion", source.database_id, "—")
        elif isinstance(source, GetOnBoardSourceConfig):
            table.add_row("getonboard", ", ".join(source.categories), "Get on Board")
        elif isinstance(source, EpamSourceConfig):
            table.add_row("epam", source.country, "EPAM Anywhere")
        elif isinstance(source, HimalayasSourceConfig):
            table.add_row("himalayas", ", ".join(source.queries), "Himalayas")
        elif isinstance(source, JobicySourceConfig):
            table.add_row("jobicy", source.geo, "Jobicy")

    Console().print(table)


@eval_app.callback()
def eval_command(
    ctx: typer.Context,
    model: Annotated[
        list[str] | None,
        typer.Option("--model", help="Model to evaluate (provider from config). Repeatable."),
    ] = None,
    pairs: Annotated[Path, typer.Option("--pairs", help="Pairs file.")] = Path("eval/pairs.yaml"),
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    threshold: Annotated[
        int | None, typer.Option("--threshold", help="Score threshold for agreement.")
    ] = None,
) -> None:
    """Compare models against your own scores: agreement and cost."""
    if ctx.invoked_subcommand is not None:
        return
    models = model or []
    if not models:
        raise _command_error(
            "Pass at least one --model, or run `argospipe eval sample`.",
            json_output,
            field="model",
        )
    if not pairs.exists():
        raise _command_error(
            f"Pairs file not found: {pairs}. Copy eval/pairs.example.yaml to {pairs} and edit it.",
            json_output,
            file=str(pairs),
        )
    try:
        config = load_config() if config_path().exists() else Config()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        if not json_output:
            raise
        raise _command_error(
            "Could not load the config.", json_output, file=str(config_path())
        ) from exc
    api_key = get_api_key(config.provider)
    if not api_key:
        raise _command_error(
            f"No API key for {config.provider}. "
            f"Set {PROVIDER_ENV[config.provider]} or run `argospipe init`.",
            json_output,
        )

    try:
        loaded = load_pairs(pairs)
        default_profile = load_profile() if profile_path().exists() else None
        for model_name in models:
            require_model_pricing(model_name, config.pricing)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        message = f"Eval failed: {exc}"
        if json_output:
            message = message.replace(api_key, "[redacted]")
        raise _command_error(message, json_output) from exc

    if threshold is None:
        threshold = default_profile.preferences.threshold if default_profile else 70

    def eval_provider_factory(model_name: str) -> LLMProvider:
        return make_provider(config.model_copy(update={"model": model_name}))

    try:
        result = asyncio.run(
            run_eval(
                loaded,
                models,
                eval_provider_factory,
                config,
                default_profile,
                threshold,
                config.match_concurrency,
            )
        )
    except (OSError, ValueError, anthropic.AnthropicError, openai.OpenAIError) as exc:
        if not json_output:
            raise
        raise _command_error("Could not complete the evaluation.", json_output) from exc
    if json_output:
        for model_result in result.models:
            for row in model_result.rows:
                if row.error:
                    row.error = row.error.replace(api_key, "[redacted]")
        jsonout.success([], **result.model_dump(mode="json"))
    else:
        _print_eval(result)


@eval_app.command("sample")
def eval_sample_command(
    ctx: typer.Context,
    n: Annotated[int, typer.Option("--n", help="Number of pairs to sample.")] = 40,
    out: Annotated[Path, typer.Option("--out", help="Output pairs file.")] = Path(
        "eval/pairs.yaml"
    ),
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite an existing pairs file.")
    ] = False,
    seed: Annotated[int | None, typer.Option("--seed", help="Random seed for sampling.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Sample offers from your local database into an eval pairs file."""
    json_output = json_output or bool(ctx.parent and ctx.parent.params.get("json_output"))
    db_file = db_path()
    if not db_file.exists():
        raise _command_error(
            f"Database not found: {db_file}. Run `argospipe run` to populate it.",
            json_output,
            file=str(db_file),
        )

    try:
        default_profile = load_profile() if profile_path().exists() else None
        threshold = eval_threshold_from_profile(
            default_profile.preferences.threshold if default_profile else None
        )
        with closing(connect(db_file)) as conn:
            try:
                count = sample_pairs_to_file(conn, out, n, threshold, seed, force)
            except (FileExistsError, ValueError) as exc:
                raise _command_error(str(exc), json_output) from exc
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        if not json_output:
            raise
        raise _command_error("Could not sample offers.", json_output) from exc

    if json_output:
        jsonout.success([], pairs=count, out=str(out))
    else:
        typer.echo(f"Wrote {count} pairs to {out}.")


def _print_eval(result: EvalResult) -> None:
    table = Table(
        "Model",
        "MAE",
        f"Agreement (>= {result.threshold})",
        "Failures",
        "Tokens in/out",
        "Cost",
        title=f"Eval: {result.pairs} pairs",
    )
    for m in result.models:
        table.add_row(
            m.model,
            "n/a" if m.mae is None else f"{m.mae:.1f}",
            "n/a" if m.agreement_pct is None else f"{m.agreement_pct:.0f}%",
            str(m.failures),
            f"{m.tokens_in}/{m.tokens_out}",
            "n/a" if m.cost_usd is None else f"${m.cost_usd:.4f}",
        )
    Console().print(table)


_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _parse_time(value: str, json_output: bool) -> tuple[int, int]:
    match = _TIME_RE.match(value)
    if match and int(match[1]) < 24 and int(match[2]) < 60:
        return int(match[1]), int(match[2])
    message = f"Invalid time '{value}'. Use HH:MM (24-hour), for example 09:00."
    if json_output:
        raise _command_error(message, json_output, field="at")
    typer.echo(message, err=True)
    raise typer.Exit(2)


@app.command()
def schedule(
    at: Annotated[
        list[str] | None,
        typer.Option("--at", help="Daily run time, HH:MM. Repeat for a second time."),
    ] = None,
    remove: Annotated[bool, typer.Option("--remove", help="Remove the schedule.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Run argospipe every day (launchd on macOS, cron on Linux)."""
    times = [_parse_time(value, json_output) for value in at or ["09:00"]]
    if len(times) > 2 or len(set(times)) != len(times):
        message = "Use --at once or twice, with different times."
        if json_output:
            raise _command_error(message, json_output, field="at")
        typer.echo(message, err=True)
        raise typer.Exit(2)
    hour, minute = times[0]
    second: dict[str, Any] = {"second": times[1]} if len(times) > 1 else {}
    platform = scheduler.current_platform()
    action = "remove" if remove else "install"
    try:
        executable = scheduler.resolve_executable()
        log_dir = data_dir()
        log_file = log_dir / scheduler.LOG_NAME
        if platform == "darwin":
            if remove:
                removed = scheduler.remove_macos()
                detail = "Removed the launchd agent." if removed else "No schedule installed."
            else:
                plist = scheduler.install_macos(executable, hour, minute, log_dir, **second)
                detail = f"Installed launchd agent {scheduler.LABEL} at {plist}."
        elif platform.startswith("linux"):
            if remove:
                removed = scheduler.remove_linux()
                detail = "Removed the crontab line." if removed else "No schedule installed."
            else:
                line = scheduler.install_linux(executable, hour, minute, log_dir, **second)
                detail = f"Installed crontab line:\n{line}"
        elif remove:
            detail = "Nothing was installed on Windows. Delete the task in Task Scheduler."
        else:
            action = "instructions"
            detail = scheduler.windows_instructions(executable, hour, minute, **second)
    except (OSError, RuntimeError) as exc:
        raise _command_error(f"Schedule failed: {exc}", json_output) from exc

    time = ", ".join(f"{h:02d}:{m:02d}" for h, m in times)
    if json_output:
        jsonout.success(
            [],
            action=action,
            platform=platform,
            at=None if remove else time,
            detail=detail,
            log_file=str(log_file) if action == "install" else None,
        )
    else:
        typer.echo(detail)
        if action == "install":
            typer.echo(f"Runs daily at {time}. Logs: {log_file}")
