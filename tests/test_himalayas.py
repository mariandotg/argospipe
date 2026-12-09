import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from argospipe.config import Config, HimalayasSourceConfig
from argospipe.pipeline import build_source
from argospipe.sources import himalayas
from argospipe.sources.himalayas import HimalayasSource
from argospipe.sources.http import SourceHTTPClient

FIXTURES = Path(__file__).parent / "fixtures" / "himalayas"
LEMON = "https://himalayas.app/companies/lemon-io/jobs/senior-react-full-stack-developer"


def _stub(name: str) -> dict[str, object]:
    return {
        "title": name,
        "companyName": "Acme",
        "guid": f"https://himalayas.app/companies/acme/jobs/{name}",
        "applicationLink": f"https://himalayas.app/companies/acme/jobs/{name}",
        "locationRestrictions": [],
        "description": "<p>text</p>",
    }


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(himalayas, "PAGE_PAUSE", 0)


def _fetch(config: HimalayasSourceConfig) -> tuple[list[httpx.Request], list]:  # type: ignore[type-arg]
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        name = f"{request.url.params['q']}_p{request.url.params.get('page', '1')}.json"
        path = FIXTURES / name
        if not path.exists():
            return httpx.Response(200, json={"offset": 0, "totalCount": 0, "jobs": []})
        return httpx.Response(200, content=path.read_bytes())

    async def run() -> list:  # type: ignore[type-arg]
        async with SourceHTTPClient(transport=httpx.MockTransport(respond)) as client:
            return await HimalayasSource(config, client=client).fetch()

    return requests, asyncio.run(run())


def test_queries_configured_country_and_paging() -> None:
    requests, _ = _fetch(HimalayasSourceConfig(queries=["java", "node"]))

    assert [(r.url.params["q"], r.url.params.get("page", "1")) for r in requests] == [
        ("java", "1"),
        ("java", "2"),
        ("java", "3"),
        ("node", "1"),
        ("node", "2"),
    ]
    assert {r.url.params["country"] for r in requests} == {"AR"}
    assert {r.url.params["sort"] for r in requests} == {"recent"}


def test_pages_until_an_empty_page_even_when_total_count_is_stale() -> None:
    pages = {
        1: {"offset": 0, "totalCount": 2, "jobs": [_stub("a"), _stub("b")]},
        2: {"offset": 2, "totalCount": 2, "jobs": [_stub("c")]},
        3: {"offset": 3, "totalCount": 2, "jobs": []},
    }
    requested: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested.append(page)
        return httpx.Response(200, json=pages[page])

    async def run() -> list:  # type: ignore[type-arg]
        async with SourceHTTPClient(transport=httpx.MockTransport(respond)) as client:
            return await HimalayasSource(
                HimalayasSourceConfig(queries=["x"]), client=client
            ).fetch()

    jobs = asyncio.run(run())

    assert requested == [1, 2, 3]
    assert [job.title for job in jobs] == ["a", "b", "c"]


def test_stops_at_max_pages(caplog: pytest.LogCaptureFixture) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        page = request.url.params["page"]
        return httpx.Response(200, json={"offset": 0, "totalCount": 0, "jobs": [_stub(page)]})

    async def run() -> list:  # type: ignore[type-arg]
        async with SourceHTTPClient(transport=httpx.MockTransport(respond)) as client:
            return await HimalayasSource(
                HimalayasSourceConfig(queries=["x"], max_pages=2), client=client
            ).fetch()

    with caplog.at_level("INFO"):
        jobs = asyncio.run(run())

    assert len(jobs) == 2
    assert "Himalayas" in caplog.text


def test_max_pages_default_and_bounds() -> None:
    assert HimalayasSourceConfig().max_pages == 5
    with pytest.raises(ValidationError):
        HimalayasSourceConfig(max_pages=0)


def test_default_queries() -> None:
    assert HimalayasSourceConfig().queries == ["backend", "java", "node", "python", "tech lead"]


def test_dedups_the_same_offer_across_queries() -> None:
    _, jobs = _fetch(HimalayasSourceConfig(queries=["java", "node"]))

    ids = [job.external_id for job in jobs]
    assert len(ids) == len(set(ids)) == 8
    assert ids.count(LEMON) == 1


def test_empty_restrictions_mean_worldwide_otherwise_list_countries() -> None:
    _, jobs = _fetch(HimalayasSourceConfig(queries=["java"]))

    by_title = {job.title: job for job in jobs}
    assert by_title["Senior Software Engineer, Remote - Contract"].location == "Worldwide"
    lemon = by_title["Senior React Full-stack Developer"]
    assert lemon.location is not None
    assert lemon.location.split(", ")[:2] == ["Albania", "Andorra"]
    assert "Argentina" in lemon.location


def test_maps_fields_and_keeps_original_application_link() -> None:
    _, jobs = _fetch(HimalayasSourceConfig(queries=["java"]))

    job = jobs[0]
    assert job.company == "lemon.io"
    assert job.source == "himalayas"
    assert job.source_name == "Himalayas"
    assert job.modality == "remote"
    assert job.external_id == LEMON
    assert job.url == f"{LEMON}?utm_source=api"
    assert job.posted_at == "2026-11-10"
    assert job.description is not None
    assert "<" not in job.description and "helps companies in the US" in job.description


def test_build_source_and_config_parse_himalayas() -> None:
    config = Config.model_validate({"sources": [{"type": "himalayas", "queries": ["go"]}]})

    assert config.sources == [HimalayasSourceConfig(queries=["go"])]
    assert isinstance(build_source(config.sources[0]), HimalayasSource)
