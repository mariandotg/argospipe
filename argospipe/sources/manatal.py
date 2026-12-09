import asyncio
import logging
import re
import unicodedata
from typing import Any

from argospipe.config import Modality
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient

logger = logging.getLogger(__name__)

SITE = "https://www.careers-page.com"
MAX_PAGES = 50
PAGE_PAUSE = 0.5
_SIGNALS: tuple[tuple[Modality, str], ...] = (
    ("hybrid", r"\b(?:hybrid|hibrid[oa])\b"),
    ("remote", r"\b(?:remote|remoto|remota|remotely)\b"),
    ("onsite", r"\b(?:on[ -]?site|in[ -]?office|presencial)\b"),
)


def _plain(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _signal(text: str) -> Modality | None:
    plain = _plain(text)
    return next((kind for kind, pattern in _SIGNALS if re.search(pattern, plain)), None)


def modality_from_text(title: str, description: str) -> Modality | None:
    return _signal(f"{title}\n{description}")


class ManatalSource:
    def __init__(
        self, slug: str, name: str | None = None, client: SourceHTTPClient | None = None
    ) -> None:
        self.slug = slug
        self.name = name or slug
        self._company_override = name
        self._client = client
        self._semaphore = asyncio.Semaphore(1)

    async def fetch(self) -> list[RawJob]:
        if self._client is None:
            async with SourceHTTPClient(semaphore=self._semaphore) as client:
                return await self._fetch(client)
        return await self._fetch(self._client)

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        jobs: dict[str, RawJob] = {}
        url: str | None = f"{SITE}/api/v1.0/c/{self.slug}/jobs/"
        for page in range(MAX_PAGES):
            if url is None:
                break
            if page:
                await asyncio.sleep(PAGE_PAUSE)
            data: dict[str, Any] = (await client.get(url)).json()
            for item in data.get("results") or []:
                if isinstance(item, dict):
                    job = self._job(item)
                    jobs.setdefault(job.external_id, job)
            next_url = data.get("next")
            url = next_url if isinstance(next_url, str) and next_url else None
        if url is not None:
            logger.warning(
                "Manatal %s: stopped after %d pages; some offers were not fetched",
                self.slug,
                MAX_PAGES,
            )
        return list(jobs.values())

    def _job(self, item: dict[str, Any]) -> RawJob:
        company = self._company_override or self.slug
        title = str(item["position_name"])
        description = _description(item.get("description") or "")
        location = item.get("location_display")
        return RawJob(
            title=title,
            company=company,
            url=f"{SITE}/{self.slug}/job/{item['hash']}",
            location=location.strip() or None if isinstance(location, str) else None,
            modality=modality_from_text(title, description),
            description=description,
            source_name=company,
            source=f"manatal:{self.slug}",
            external_id=str(item["id"]),
        )
