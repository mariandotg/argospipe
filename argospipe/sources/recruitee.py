import asyncio
from typing import Any

from argospipe.config import Modality
from argospipe.sources.base import RawJob
from argospipe.sources.greenhouse import _description
from argospipe.sources.http import SourceHTTPClient


def _modality(offer: dict[str, Any]) -> Modality | None:
    if offer.get("remote") is True:
        return "remote"
    if offer.get("hybrid") is True:
        return "hybrid"
    if offer.get("on_site") is True:
        return "onsite"
    return None


def _location(offer: dict[str, Any]) -> str | None:
    parts: list[str] = []
    for value in [offer.get("location")] + [
        (loc.get("name") or loc.get("country")) for loc in offer.get("locations") or []
    ]:
        if isinstance(value, str) and value.strip() and value.strip() not in parts:
            parts.append(value.strip())
    return "; ".join(parts) or None


def _offer_description(offer: dict[str, Any]) -> str | None:
    sections = [
        _description(html)
        for html in (offer.get("description"), offer.get("requirements"))
        if isinstance(html, str) and html.strip()
    ]
    text = "\n".join(section for section in sections if section)
    return text or None


class RecruiteeSource:
    def __init__(
        self, slug: str, name: str | None = None, client: SourceHTTPClient | None = None
    ) -> None:
        self.slug = slug
        self.name = name or slug
        self._company_override = name
        self._client = client
        self._semaphore = asyncio.Semaphore(2)

    async def fetch(self) -> list[RawJob]:
        if self._client is None:
            async with SourceHTTPClient(semaphore=self._semaphore) as client:
                return await self._fetch(client)
        return await self._fetch(self._client)

    async def _fetch(self, client: SourceHTTPClient) -> list[RawJob]:
        response = await client.get(f"https://{self.slug}.recruitee.com/api/offers/")
        data: dict[str, Any] = response.json()
        company = self._company_override or self.slug
        jobs: list[RawJob] = []
        for offer in data.get("offers") or []:
            if offer.get("status") != "published":
                continue
            published_at = offer.get("published_at")
            jobs.append(
                RawJob(
                    title=offer["title"],
                    company=company,
                    url=offer["careers_url"],
                    location=_location(offer),
                    modality=_modality(offer),
                    description=_offer_description(offer),
                    posted_at=published_at[:10] if published_at else None,
                    source_name=company,
                    source=f"recruitee:{self.slug}",
                    external_id=str(offer["id"]),
                )
            )
        return jobs
