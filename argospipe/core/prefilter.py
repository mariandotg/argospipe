from datetime import date

from argospipe.config import Preferences
from argospipe.core.extract import generic_technologies
from argospipe.core.models import Discard, JobRecord
from argospipe.core.normalize import normalize_company, normalize_location, normalize_stack

SENIORITY_ORDER = ("intern", "junior", "semi-senior", "senior", "lead", "principal")


def _age_days(posted_at: str | None, today: date) -> int | None:
    if not posted_at:
        return None
    try:
        return (today - date.fromisoformat(posted_at[:10])).days
    except ValueError:
        return None


def prefilter(
    jobs: list[JobRecord],
    preferences: Preferences,
    *,
    profile_stack: list[str] | None = None,
    today: date | None = None,
) -> tuple[list[JobRecord], list[Discard]]:
    today = today or date.today()
    generic = generic_technologies()
    known_stack = normalize_stack(profile_stack or []) - generic
    kept: list[JobRecord] = []
    discards: list[Discard] = []
    countries = {
        normalized
        for country in preferences.countries
        if (normalized := normalize_location(country))
    }
    excluded_companies = {
        normalized
        for company in preferences.excluded_companies
        if (normalized := normalize_company(company))
    }

    for job in jobs:
        reasons: list[str] = []
        if (
            job.seniority is not None
            and preferences.min_seniority is not None
            and SENIORITY_ORDER.index(job.seniority)
            < SENIORITY_ORDER.index(preferences.min_seniority)
        ):
            reasons.append(
                f"Seniority {job.seniority} is below minimum {preferences.min_seniority}"
            )

        if (
            job.modality is not None
            and preferences.modalities
            and job.modality not in preferences.modalities
        ):
            reasons.append(f"Modality {job.modality} is not in preferred modalities")

        location = normalize_location(job.location)
        if (
            countries
            and location
            and not any(f" {country} " in f" {location} " for country in countries)
        ):
            reasons.append(f"Location {job.location} is outside preferred countries")

        age = _age_days(job.posted_at, today)
        label = "Posted"
        if age is None:
            age = _age_days(job.first_seen, today)
            label = "First seen"
        max_age = preferences.max_age_days
        if max_age is not None and age is not None and age > max_age:
            reasons.append(f"{label} {age} days ago, older than {max_age}")

        company = normalize_company(job.company)
        if company and company in excluded_companies:
            reasons.append(f"Company {job.company} is excluded")

        specific = {
            name: tech
            for tech in job.stack
            for name in normalize_stack([tech])
            if name not in generic
        }
        if known_stack and len(specific) >= 2 and not specific.keys() & known_stack:
            reasons.append(f"Stack {', '.join(specific.values())} shares nothing with the profile")

        if reasons:
            discards.append(
                Discard(fingerprint=job.fingerprint, stage="prefiltered_out", reasons=reasons)
            )
        else:
            kept.append(job)

    return kept, discards
