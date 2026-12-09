import asyncio
from datetime import UTC, datetime
from typing import Any

from argospipe.config import GetOnBoardSourceConfig, Modality
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient

API = "https://www.getonbrd.com/api/v0"
PER_PAGE = 100
MAX_PAGES = 10
SECTIONS = (
    ("functions_headline", "functions"),
    ("description_headline", "description"),
    ("desirable_headline", "desirable"),
    ("benefits_headline", "benefits"),
)


def modality_from_remote_modality(value: object) -> Modality | None:
    if value in ("fully_remote", "remote_local"):
        return "remote"
    if value == "hybrid":
        return "hybrid"
    if value == "no_remote":
        return "onsite"
    return None


def _company(attributes: dict[str, Any]) -> dict[str, Any]:
    company = attributes.get("company")
    data = company.get("data") if isinstance(company, dict) else None
    found = data.get("attributes") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def _location(remote_modality: object, company_country: object) -> str | None:
    if remote_modality == "fully_remote":
        return "Remote"
    if remote_modality == "remote_local":
        return f"Remote, residents of {company_country} only" if company_country else "Remote"
    return None


def _description_text(attributes: dict[str, Any]) -> str:
    parts: list[str] = []
    for headline_key, body_key in SECTIONS:
        body = attributes.get(body_key)
        if not isinstance(body, str) or not body.strip():
            continue
        headline = attributes.get(headline_key)
        if isinstance(headline, str) and headline.strip():
            parts.append(headline.strip())
        parts.append(_description(body))
    facts: list[str] = []
    low, high = attributes.get("min_salary"), attributes.get("max_salary")
    if isinstance(low, int) and isinstance(high, int):
        facts.append(f"Salary: USD {low}-{high} per month (published range)")
    applications = attributes.get("applications_count")
    if isinstance(applications, int):
        facts.append(f"Applications so far: {applications}")
    return "\n".join([*facts, *parts])


def _signals(attributes: dict[str, Any]) -> dict[str, Any]:
    low, high = attributes.get("min_salary"), attributes.get("max_salary")
    has_salary = isinstance(low, int) and isinstance(high, int)
    applications = attributes.get("applications_count")
    return {
        "applications_count": applications if isinstance(applications, int) else None,
        "salary_min": low if has_salary else None,
        "salary_max": high if has_salary else None,
        "salary_currency": "USD" if has_salary else None,
        "salary_period": "month" if has_salary else None,
    }


def _posted_at(published_at: object) -> str | None:
    if not isinstance(published_at, int | float):
        return None
    return datetime.fromtimestamp(published_at, tz=UTC).strftime("%Y-%m-%d")


class GetOnBoardSource:
    def __init__(
        self, config: GetOnBoardSourceConfig, client: SourceHTTPClient | None = None
    ) -> None:
        self.config = config
        self.name = f"getonboard:{','.join(config.categories)}"
        self._client = client
        self._semaphore = asyncio.Semaphore(2)

    async def fetch(self) -> list[RawJob]:
        if self._client is None:
            async with SourceHTTPClient(semaphore=self._semaphore) as client:
                return await self._fetch(client)
        return await self._fetch(self._client)

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        jobs: dict[str, RawJob] = {}
        for category in self.config.categories:
            page, total_pages = 1, 1
            while page <= min(total_pages, MAX_PAGES):
                url = (
                    f"{API}/categories/{category}/jobs?per_page={PER_PAGE}&page={page}"
                    "&expand=%5B%22company%22%5D"
                )
                data: dict[str, Any] = (await client.get(url)).json()
                total_pages = int((data.get("meta") or {}).get("total_pages") or 1)
                for item in data.get("data") or []:
                    job = self._job(item)
                    if job is not None:
                        jobs.setdefault(job.external_id, job)
                page += 1
        return list(jobs.values())

    def _job(self, item: object) -> RawJob | None:
        if not isinstance(item, dict) or not isinstance(item.get("attributes"), dict):
            return None
        attributes: dict[str, Any] = item["attributes"]
        remote_modality = attributes.get("remote_modality")
        if remote_modality not in self.config.remote_modalities:
            return None
        company = _company(attributes)
        links = item.get("links")
        public_url = links.get("public_url") if isinstance(links, dict) else None
        return RawJob(
            title=attributes["title"],
            company=company.get("name") or "Unknown",
            url=public_url or f"https://www.getonbrd.com/jobs/{item['id']}",
            location=_location(remote_modality, company.get("country")),
            modality=modality_from_remote_modality(remote_modality),
            description=_description_text(attributes),
            **_signals(attributes),
            posted_at=_posted_at(attributes.get("published_at")),
            source_name="Get on Board",
            source="getonboard",
            external_id=str(item["id"]),
        )
