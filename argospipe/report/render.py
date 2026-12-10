from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Literal, TypedDict

from jinja2 import Environment, PackageLoader, select_autoescape

from argospipe.core.models import Discard, JobRecord, RunMatch, RunResult
from argospipe.core.prefilter import age_days

_TEMPLATE = "template.html.j2"
_CREDITS = {"himalayas": "Himalayas", "jobicy": "Jobicy"}
JOB_ID_LENGTH = 8
HIDDEN_STATUSES = frozenset({"applied", "discarded"})
_EMAIL = re.compile(r"(?<![\w./])[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_NOT_CONTACT = (
    "accessib",
    "accessiblity",
    "noreply",
    "no-reply",
    "donotreply",
    "privacy",
    "belonging",
)


class _DiscardGroup(TypedDict):
    reason: str
    count: int
    fingerprints: list[str]


def _split_matches(
    matches: list[RunMatch], threshold: int
) -> tuple[list[RunMatch], list[RunMatch], list[RunMatch]]:
    eligible = [m for m in matches if m.result.remote_eligible != "no"]
    recommended = [m for m in eligible if m.result.score >= threshold]
    below = [m for m in eligible if m.result.score < threshold]
    ineligible = [m for m in matches if m.result.remote_eligible == "no"]

    def key(m: RunMatch) -> int:
        return m.result.score

    return (
        sorted(recommended, key=key, reverse=True),
        sorted(below, key=key, reverse=True),
        sorted(ineligible, key=key, reverse=True),
    )


def _group_discards_by_reason(
    discards: list[Discard],
    stage: Literal["prefiltered_out", "ranked_out"],
) -> list[_DiscardGroup]:
    by_reason: dict[str, list[str]] = defaultdict(list)
    for discard in discards:
        if discard.stage != stage:
            continue
        reasons = discard.reasons or ["(no reason)"]
        for reason in reasons:
            by_reason[reason].append(discard.fingerprint)
    groups: list[_DiscardGroup] = [
        {"reason": reason, "count": len(fingerprints), "fingerprints": fingerprints}
        for reason, fingerprints in by_reason.items()
    ]
    groups.sort(key=lambda g: (-g["count"], g["reason"]))
    return groups


def _safe_url(url: str | None) -> str | None:
    """Offer URLs are untrusted: only http(s) links are rendered."""
    if url and url.strip().lower().startswith(("http://", "https://")):
        return url.strip()
    return None


def _credits(result: RunResult) -> dict[str, list[tuple[str, str]]]:
    """Boards whose terms require a credit link; their external_id is the offer page URL."""
    found: dict[str, dict[str, tuple[str, str]]] = {}
    for link in result.links:
        label = _CREDITS.get(link.source)
        url = _safe_url(link.external_id)
        if label and url:
            found.setdefault(link.fingerprint, {}).setdefault(link.source, (label, url))
    return {
        fingerprint: [by_source[source] for source in _CREDITS if source in by_source]
        for fingerprint, by_source in found.items()
    }


def _ago(days: int) -> str:
    if days <= 0:
        return "hoy"
    return "hace 1 día" if days == 1 else f"hace {days} días"


def _date_label(job: JobRecord, today: date) -> str:
    age = age_days(job.posted_at, today)
    if job.posted_at and age is not None:
        return f"Publicada {job.posted_at[:10]} · {_ago(age)}"
    seen = f"vista por primera vez {job.first_seen[:10]}"
    return f"Sin fecha de publicación · {seen}"


def _contact_emails(job: JobRecord) -> list[str]:
    found = dict.fromkeys(e.lower() for e in _EMAIL.findall(job.description or ""))
    return [e for e in found if not any(word in e.split("@")[0] for word in _NOT_CONTACT)]


def _environment() -> Environment:
    environment = Environment(
        loader=PackageLoader("argospipe.report", ""),
        autoescape=select_autoescape(enabled_extensions=("html", "j2")),
    )
    environment.filters["safe_url"] = _safe_url
    environment.filters["short_id"] = lambda fingerprint: fingerprint[:JOB_ID_LENGTH]
    return environment


def render(
    result: RunResult,
    path: Path,
    *,
    threshold: int = 70,
    statuses: dict[str, str] | None = None,
    show_all: bool = False,
    new: set[str] | None = None,
    today: date | None = None,
) -> Path:
    statuses = statuses or {}
    matches = result.matches
    discards = result.discards
    if not show_all:
        matches = [m for m in matches if statuses.get(m.job.fingerprint) not in HIDDEN_STATUSES]
        discards = [d for d in discards if statuses.get(d.fingerprint) not in HIDDEN_STATUSES]
    recommended, below_threshold, ineligible = _split_matches(matches, threshold)
    html = (
        _environment()
        .get_template(_TEMPLATE)
        .render(
            result=result,
            threshold=threshold,
            credits=_credits(result),
            statuses=statuses,
            new=new or set(),
            emails={m.job.fingerprint: _contact_emails(m.job) for m in matches},
            dates={m.job.fingerprint: _date_label(m.job, today or date.today()) for m in matches},
            recommended=recommended,
            below_threshold=below_threshold,
            ineligible=ineligible,
            prefiltered_groups=_group_discards_by_reason(discards, "prefiltered_out"),
            ranked_groups=_group_discards_by_reason(discards, "ranked_out"),
        )
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return path
