import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from argospipe.config import HimalayasSourceConfig
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient

API = "https://himalayas.app/jobs/api/search"
logger = logging.getLogger(__name__)
MAX_PAGES = 50
PAGE_PAUSE = 1.0


def _posted_at(value: object) -> str | None:
    if not isinstance(value, int | float):
        return None
    return datetime.fromtimestamp(value, tz=UTC).strftime("%Y-%m-%d")


def _location(item: dict[str, Any]) -> str:
    countries = [c for c in item.get("locationRestrictions") or [] if isinstance(c, str)]
    return ", ".join(countries) if countries else "Worldwide"


class HimalayasSource:
    def __init__(
        self, config: HimalayasSourceConfig, client: SourceHTTPClient | None = None
    ) -> None:
        self.config = config
        self.name = "himalayas"
        self._client = client
        self._semaphore = asyncio.Semaphore(1)

    async def fetch(self) -> list[RawJob]:
        if self._client is None:
            async with SourceHTTPClient(semaphore=self._semaphore) as client:
                return await self._fetch(client)
        return await self._fetch(self._client)

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        jobs: dict[str, RawJob] = {}
        first = True
        for query in self.config.queries:
            for page in range(1, MAX_PAGES + 1):
                if not first:
                    await asyncio.sleep(PAGE_PAUSE)
                first = False
                params = urlencode(
                    {"country": self.config.country, "sort": "recent", "q": query, "page": page}
                )
                data: dict[str, Any] = (await client.get(f"{API}?{params}")).json()
                items = data.get("jobs") or []
                for item in items:
                    job = self._job(item)
                    if job is not None:
                        jobs.setdefault(job.external_id, job)
                if not items:
                    break
            else:
                logger.warning(
                    "Himalayas: query %r stopped after %d pages; some offers were not fetched",
                    query,
                    MAX_PAGES,
                )
        return list(jobs.values())

    def _job(self, item: object) -> RawJob | None:
        if not isinstance(item, dict) or not item.get("guid") or not item.get("title"):
            return None
        description = item.get("description")
        return RawJob(
            title=item["title"],
            company=item.get("companyName") or "Unknown",
            url=item.get("applicationLink") or item["guid"],
            location=_location(item),
            modality="remote",
            description=_description(description) if isinstance(description, str) else None,
            posted_at=_posted_at(item.get("pubDate")),
            source_name="Himalayas",
            source="himalayas",
            external_id=str(item["guid"]),
        )
