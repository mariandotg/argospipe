import asyncio
import logging
from typing import Any

from argospipe.config import Modality
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient, SourceNotFoundError

logger = logging.getLogger(__name__)

_DETAIL_PAUSE_S = 0.5


def modality_from_location_type(location_type: object) -> Modality | None:
    if location_type == "1":
        return "remote"
    if location_type == "2":
        return "hybrid"
    if location_type == "0":
        return "onsite"
    return None


def _clean(value: object) -> str:
    return value.split("#", 1)[0].strip() if isinstance(value, str) else ""


def _location(job: dict[str, Any]) -> str | None:
    if job.get("locationType") == "1":
        country = _clean((job.get("atsLocation") or {}).get("country"))
        return country or None
    place = job.get("location") or {}
    parts = [_clean(place.get("city")), _clean(place.get("state"))]
    return ", ".join(part for part in parts if part and part != "*") or None


class BambooHRSource:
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

    async def _detail(self, client: SourceHTTPClient, job_id: str) -> dict[str, Any] | None:
        url = f"https://{self.slug}.bamboohr.com/careers/{job_id}/detail"
        try:
            response = await client.get(url)
        except SourceNotFoundError:
            logger.warning("bamboohr:%s detail for job %s not found", self.slug, job_id)
            return None
        opening: dict[str, Any] = response.json()["result"]["jobOpening"]
        return opening

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        response = await client.get(f"https://{self.slug}.bamboohr.com/careers/list")
        listed: list[dict[str, Any]] = response.json()["result"]
        company = self._company_override or self.slug
        jobs: list[RawJob] = []
        first_detail = True
        for item in listed:
            job_id = str(item["id"])
            modality = modality_from_location_type(item.get("locationType"))
            description: str | None = None
            posted_at: str | None = None
            if modality == "remote":
                if not first_detail:
                    await asyncio.sleep(_DETAIL_PAUSE_S)
                first_detail = False
                detail = await self._detail(client, job_id)
                if detail is not None:
                    html = detail.get("description") or ""
                    description = _description(html) if html.strip() else None
                    posted_at = detail.get("datePosted")
            jobs.append(
                RawJob(
                    title=item["jobOpeningName"],
                    company=company,
                    url=f"https://{self.slug}.bamboohr.com/careers/{job_id}",
                    location=_location(item),
                    modality=modality,
                    description=description,
                    posted_at=posted_at,
                    source_name=company,
                    source=f"bamboohr:{self.slug}",
                    external_id=job_id,
                )
            )
        return jobs
