import asyncio
import logging
import re
from typing import Any
from urllib.parse import urlencode

from argospipe.config import JobicySourceConfig
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient

API = "https://jobicy.com/api/jobs"
logger = logging.getLogger(__name__)
MAX_PAGES = 50
PAGE_PAUSE = 0.5
PAGE_SIZE = 100
_TRANSLATION_TITLE = re.compile(r"^\s*English\s+to\s+.+\bReview\b", re.IGNORECASE)


def _location(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return ", ".join(part.strip() for part in value.split(",") if part.strip()) or None


class JobicySource:
    def __init__(self, config: JobicySourceConfig, client: SourceHTTPClient | None = None) -> None:
        self.config = config
        self.name = "jobicy"
        self._client = client
        self._semaphore = asyncio.Semaphore(1)

    async def fetch(self) -> list[RawJob]:
        if self._client is None:
            async with SourceHTTPClient(semaphore=self._semaphore) as client:
                return await self._fetch(client)
        return await self._fetch(self._client)

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        jobs: dict[str, RawJob] = {}
        params = {
            "geo": self.config.geo,
            "industry": self.config.industry,
            "level": self.config.level,
            "count": PAGE_SIZE,
        }
        cursor: str | None = None
        for page in range(MAX_PAGES):
            if page:
                await asyncio.sleep(PAGE_PAUSE)
            query = urlencode({**params, "cursor": cursor} if cursor else params, safe=",")
            data: dict[str, Any] = (await client.get(f"{API}?{query}")).json()
            for item in data.get("jobs") or []:
                job = self._job(item)
                if job is not None:
                    jobs.setdefault(job.external_id, job)
            cursor = data.get("nextCursor")
            if not cursor:
                break
        else:
            logger.warning(
                "Jobicy: stopped after %d pages; some offers were not fetched", MAX_PAGES
            )
        return list(jobs.values())

    def _job(self, item: object) -> RawJob | None:
        if not isinstance(item, dict) or not item.get("url") or not item.get("jobTitle"):
            return None
        if _TRANSLATION_TITLE.match(item["jobTitle"]):
            return None
        description = item.get("jobDescription")
        pub_date = item.get("pubDate")
        return RawJob(
            title=item["jobTitle"],
            company=item.get("companyName") or "Unknown",
            url=item["url"],
            location=_location(item.get("jobGeo")),
            modality="remote",
            description=_description(description) if isinstance(description, str) else None,
            posted_at=pub_date[:10] if isinstance(pub_date, str) else None,
            source_name="Jobicy",
            source="jobicy",
            external_id=item["url"],
        )
