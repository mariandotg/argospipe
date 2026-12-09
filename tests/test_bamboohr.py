import asyncio
import json
from pathlib import Path

import httpx
import pytest

from argospipe.sources import bamboohr
from argospipe.sources.bamboohr import BambooHRSource, modality_from_location_type
from argospipe.sources.http import SourceHTTPClient, SourceNotFoundError

FIXTURES = Path(__file__).parent / "fixtures" / "ats" / "bamboohr"


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bamboohr, "_DETAIL_PAUSE_S", 0.0)


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _router(
    list_name: str, details: dict[str, str], requests: list[httpx.Request]
) -> httpx.MockTransport:
    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/careers/list":
            return httpx.Response(200, content=_fixture(list_name))
        job_id = path.split("/")[2]
        if job_id in details:
            return httpx.Response(200, content=_fixture(details[job_id]))
        return httpx.Response(404, text="Not Found")

    return httpx.MockTransport(respond)


@pytest.mark.parametrize(
    ("location_type", "expected"),
    [("1", "remote"), ("0", "onsite"), ("2", "hybrid"), (None, None), ("9", None)],
)
def test_modality_from_location_type(location_type: str | None, expected: str | None) -> None:
    assert modality_from_location_type(location_type) == expected


def test_remote_is_only_location_type_1_and_detail_only_for_remote() -> None:
    requests: list[httpx.Request] = []
    transport = _router(
        "parser.json", {"171": "parser_171_detail.json", "469": "parser_469_detail.json"}, requests
    )

    async def run() -> None:
        async with SourceHTTPClient(transport=transport) as client:
            jobs = await BambooHRSource("parser", "Parser", client=client).fetch()

        by_id = {job.external_id: job for job in jobs}
        assert set(by_id) == {"86", "133", "171", "469"}
        assert {i: j.modality for i, j in by_id.items()} == {
            "86": "hybrid",
            "133": "hybrid",
            "171": "remote",
            "469": "remote",
        }
        remote = by_id["171"]
        assert remote.title == "Senior Mobile Engineer (React Native)"
        assert remote.company == "Parser"
        assert remote.source == "bamboohr:parser"
        assert remote.url == "https://parser.bamboohr.com/careers/171"
        assert remote.location == "Spain"
        assert remote.posted_at == "2026-09-02"
        assert remote.description and "<" not in remote.description
        assert by_id["86"].missing_description
        assert by_id["86"].location == "Argentina, Remote"

    asyncio.run(run())
    detail_ids = sorted(r.url.path.split("/")[2] for r in requests if r.url.path != "/careers/list")
    assert detail_ids == ["171", "469"]


def test_remote_job_without_location_keeps_none() -> None:
    requests: list[httpx.Request] = []
    transport = _router("bitso.json", {"1005": "bitso_1005_detail.json"}, requests)

    async def run() -> None:
        async with SourceHTTPClient(transport=transport) as client:
            jobs = await BambooHRSource("bitso", client=client).fetch()
        remote = [job for job in jobs if job.modality == "remote"]
        assert [job.external_id for job in remote] == ["1005"]
        assert remote[0].title == "Software Engineer - Latam & Europe"
        assert remote[0].location is None
        assert remote[0].company == "bitso"
        assert not remote[0].missing_description

    asyncio.run(run())


def test_missing_detail_keeps_job_without_description() -> None:
    requests: list[httpx.Request] = []
    transport = _router("parser.json", {"469": "parser_469_detail.json"}, requests)

    async def run() -> None:
        async with SourceHTTPClient(transport=transport) as client:
            jobs = await BambooHRSource("parser", client=client).fetch()
        by_id = {job.external_id: job for job in jobs}
        assert by_id["171"].modality == "remote"
        assert by_id["171"].missing_description
        assert not by_id["469"].missing_description

    asyncio.run(run())


def test_empty_board_returns_no_jobs() -> None:
    requests: list[httpx.Request] = []
    transport = _router("empty.json", {}, requests)

    async def run() -> None:
        async with SourceHTTPClient(transport=transport) as client:
            assert await BambooHRSource("muttdata", client=client).fetch() == []

    asyncio.run(run())
    assert len(requests) == 1


def test_unknown_slug_raises_not_found() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="Not Found"))

    async def run() -> None:
        async with SourceHTTPClient(transport=transport) as client:
            with pytest.raises(SourceNotFoundError):
                await BambooHRSource("nope", client=client).fetch()

    asyncio.run(run())


def test_fixtures_are_valid_json() -> None:
    for path in FIXTURES.glob("*.json"):
        assert "result" in json.loads(path.read_text())
