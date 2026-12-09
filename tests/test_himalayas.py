import asyncio
from pathlib import Path

import httpx
import pytest

from argospipe.config import Config, HimalayasSourceConfig
from argospipe.pipeline import build_source
from argospipe.sources import himalayas
from argospipe.sources.himalayas import HimalayasSource
from argospipe.sources.http import SourceHTTPClient

FIXTURES = Path(__file__).parent / "fixtures" / "himalayas"
LEMON = "https://himalayas.app/companies/lemon-io/jobs/senior-react-full-stack-developer"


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
        ("node", "1"),
    ]
    assert {r.url.params["country"] for r in requests} == {"AR"}
    assert {r.url.params["sort"] for r in requests} == {"recent"}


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
