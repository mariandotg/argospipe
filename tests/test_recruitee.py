import asyncio
import json
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest

from argospipe.sources.http import SourceHTTPClient, SourceNotFoundError
from argospipe.sources.recruitee import RecruiteeSource

FIXTURES = Path(__file__).parent / "fixtures" / "ats" / "recruitee"


def _client(body: bytes | Mapping[str, object], seen: list[httpx.Request]) -> SourceHTTPClient:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=content)

    return SourceHTTPClient(transport=httpx.MockTransport(respond))


def test_recorded_board_maps_jobs() -> None:
    fixture = (FIXTURES / "somniosoftware.json").read_bytes()
    original = {o["id"]: o for o in json.loads(fixture)["offers"]}
    seen: list[httpx.Request] = []

    async def run() -> None:
        async with _client(fixture, seen) as client:
            jobs = await RecruiteeSource("somniosoftware", "Somnio", client=client).fetch()

        assert len(jobs) == 3
        by_id = {job.external_id: job for job in jobs}
        remote = by_id["2842887"]
        raw = original[2842887]
        assert remote.title == "Senior .NET Developer"
        assert remote.company == "Somnio"
        assert remote.source == "recruitee:somniosoftware"
        assert remote.url == raw["careers_url"]
        assert remote.modality == "remote"
        assert remote.posted_at == "2026-11-26"
        assert remote.location is not None
        assert "Remote job" in remote.location
        assert "Argentina" in remote.location
        assert remote.description
        assert "<" not in remote.description
        assert "About Somnio" in remote.description
        assert "What we're looking for" in remote.description

        onsite = next(job for job in jobs if job.title == "Community Lead")
        assert onsite.modality == "onsite"
        assert onsite.location and onsite.location.startswith("Montevideo, Montevideo, Uruguay")

    asyncio.run(run())
    assert [str(r.url) for r in seen] == ["https://somniosoftware.recruitee.com/api/offers/"]


def test_only_published_offers_are_returned() -> None:
    def offer(id_: int, status: str) -> dict[str, object]:
        return {
            "id": id_,
            "title": f"Job {id_}",
            "careers_url": f"https://acme.recruitee.com/o/job-{id_}",
            "status": status,
            "remote": True,
            "hybrid": False,
            "on_site": False,
            "location": "Remote job",
            "description": "<p>Hello</p>",
            "requirements": None,
            "published_at": "2026-12-01 10:00:00 UTC",
            "locations": [],
        }

    body = {"offers": [offer(1, "published"), offer(2, "draft"), offer(3, "archived")]}
    seen: list[httpx.Request] = []

    async def run() -> None:
        async with _client(body, seen) as client:
            jobs = await RecruiteeSource("acme", client=client).fetch()
        assert [job.external_id for job in jobs] == ["1"]
        assert jobs[0].company == "acme"
        assert jobs[0].location == "Remote job"

    asyncio.run(run())


def test_hybrid_and_unknown_modality() -> None:
    base: dict[str, object] = {
        "title": "T",
        "careers_url": "https://acme.recruitee.com/o/t",
        "status": "published",
        "location": "Madrid",
        "description": "",
        "requirements": "",
        "published_at": None,
        "locations": [],
    }
    body = {
        "offers": [
            {**base, "id": 1, "remote": False, "hybrid": True, "on_site": False},
            {**base, "id": 2, "remote": False, "hybrid": False, "on_site": False},
        ]
    }
    seen: list[httpx.Request] = []

    async def run() -> None:
        async with _client(body, seen) as client:
            jobs = await RecruiteeSource("acme", client=client).fetch()
        assert [job.modality for job in jobs] == ["hybrid", None]
        assert all(job.missing_description for job in jobs)
        assert all(job.posted_at is None for job in jobs)

    asyncio.run(run())


def test_empty_board_returns_no_jobs() -> None:
    async def run() -> None:
        async with _client({"offers": []}, []) as client:
            assert await RecruiteeSource("acme", client=client).fetch() == []

    asyncio.run(run())


def test_unknown_slug_raises_not_found() -> None:
    body = (FIXTURES / "not_found.json").read_bytes()
    transport = httpx.MockTransport(lambda request: httpx.Response(404, content=body))

    async def run() -> None:
        async with SourceHTTPClient(transport=transport) as client:
            with pytest.raises(SourceNotFoundError):
                await RecruiteeSource("nope", client=client).fetch()

    asyncio.run(run())
