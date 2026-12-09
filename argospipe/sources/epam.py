import asyncio
import logging
from typing import Any

from argospipe.config import EpamSourceConfig
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient

logger = logging.getLogger(__name__)

SITE = "https://careers.epam.com"
API = f"{SITE}/api/jobs/v2/search/careers"
PAGE_SIZE = 50
MAX_PAGES = 100
PAGE_PAUSE = 1.0
SECTIONS = (
    ("responsibilities", "Responsibilities"),
    ("requirements", "Requirements"),
    ("nice_to_have", "Nice to have"),
    ("technologies", "Technologies"),
    ("about_the_project", "About the project"),
    ("about_the_customer", "About the customer"),
)


def _items(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [i.strip() for i in value if isinstance(i, str) and i.strip()]


def _description_text(item: dict[str, Any]) -> str:
    parts: list[str] = []
    skills = _items(item.get("skills"))
    if skills:
        parts.append(f"Skills: {', '.join(skills)}")
    body = item.get("description")
    if isinstance(body, str) and body.strip():
        parts.append(_description(body))
    category = item.get("category")
    if isinstance(category, dict):
        for key, headline in SECTIONS:
            items = _items(category.get(key))
            if items:
                parts.append(headline)
                parts.extend(f"- {i}" for i in items)
    return "\n".join(parts)


class EpamSource:
    def __init__(self, config: EpamSourceConfig, client: SourceHTTPClient | None = None) -> None:
        self.config = config
        self.name = "epam"
        self._client = client
        self._semaphore = asyncio.Semaphore(1)

    async def fetch(self) -> list[RawJob]:
        if self._client is None:
            async with SourceHTTPClient(semaphore=self._semaphore) as client:
                return await self._fetch(client)
        return await self._fetch(self._client)

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        jobs: dict[str, RawJob] = {}
        offset = 0
        for page in range(MAX_PAGES):
            if page:
                await asyncio.sleep(PAGE_PAUSE)
            data: dict[str, Any] = (
                await client.get(f"{API}?size={PAGE_SIZE}&from={offset}")
            ).json()
            block = data.get("data") or {}
            items = block.get("jobs") or []
            for item in items:
                job = self._job(item)
                if job is not None:
                    jobs.setdefault(job.external_id, job)
            offset += PAGE_SIZE
            if not items or offset >= int(block.get("total") or 0):
                break
        else:
            logger.warning("EPAM: stopped after %d pages; some offers were not fetched", MAX_PAGES)
        return list(jobs.values())

    def _job(self, item: object) -> RawJob | None:
        if not isinstance(item, dict) or item.get("vacancy_type") != "Remote":
            return None
        countries = [
            c["name"] for c in item.get("country") or [] if isinstance(c, dict) and c.get("name")
        ]
        if self.config.country not in countries:
            return None
        seo = item.get("seo")
        path = seo.get("url") if isinstance(seo, dict) else None
        return RawJob(
            title=item["name"],
            company="EPAM",
            url=f"{SITE}{path}" if path else f"{SITE}/en/vacancy/{item['uid']}",
            location=f"Remote, {', '.join(countries)}",
            modality="remote",
            description=_description_text(item),
            posted_at=str(item["created_at"])[:10] if item.get("created_at") else None,
            source_name="EPAM Anywhere",
            source="epam",
            external_id=str(item["uid"]),
        )
