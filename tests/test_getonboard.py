import asyncio
from pathlib import Path

import httpx

from argospipe.config import Config, GetOnBoardSourceConfig
from argospipe.pipeline import build_source
from argospipe.sources.getonboard import GetOnBoardSource
from argospipe.sources.http import SourceHTTPClient

FIXTURES = Path(__file__).parent / "fixtures" / "getonboard"
FULLY_REMOTE = "desarrollador-semi-senior-vue-y-c-net-alluxi-remote-d2a3"
REMOTE_LOCAL = "semi-senior-developer-backend-golang-bilingue-23people-remote"


def _fetch(config: GetOnBoardSourceConfig) -> tuple[list[httpx.Request], list]:  # type: ignore[type-arg]
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        page = request.url.params["page"]
        return httpx.Response(200, content=(FIXTURES / f"programming_p{page}.json").read_bytes())

    async def run() -> list:  # type: ignore[type-arg]
        async with SourceHTTPClient(transport=httpx.MockTransport(respond)) as client:
            return await GetOnBoardSource(config, client=client).fetch()

    return requests, asyncio.run(run())


def test_default_keeps_only_fully_remote_jobs_across_pages() -> None:
    requests, jobs = _fetch(GetOnBoardSourceConfig(categories=["programming"]))

    assert [r.url.params["page"] for r in requests] == ["1", "2"]
    assert requests[0].url.path == "/api/v0/categories/programming/jobs"
    assert requests[0].url.params["expand"] == '["company"]'
    assert [job.external_id for job in jobs] == [FULLY_REMOTE]
    job = jobs[0]
    assert job.modality == "remote"
    assert job.location == "Remote"
    assert job.company == "Alluxi"
    assert job.source == "getonboard"
    assert job.posted_at == "2026-11-30"
    assert job.url == f"https://www.getonbrd.com/jobs/{FULLY_REMOTE}"
    assert job.description is not None
    assert "Salary: USD 1500-2500 per month" in job.description
    assert "Applications so far: 630" in job.description
    assert "<" not in job.description
    assert job.applications_count == 630
    assert (job.salary_min, job.salary_max) == (1500, 2500)
    assert (job.salary_currency, job.salary_period) == ("USD", "month")


def test_remote_local_is_opt_in_and_names_the_residency_country() -> None:
    config = GetOnBoardSourceConfig(
        categories=["programming"], remote_modalities=["fully_remote", "remote_local"]
    )
    _, jobs = _fetch(config)

    by_id = {job.external_id: job for job in jobs}
    assert set(by_id) == {FULLY_REMOTE, REMOTE_LOCAL}
    assert by_id[REMOTE_LOCAL].modality == "remote"
    assert by_id[REMOTE_LOCAL].location == "Remote, residents of CL only"


def test_hybrid_and_onsite_map_to_their_modality_when_requested() -> None:
    config = GetOnBoardSourceConfig(
        categories=["programming"], remote_modalities=["hybrid", "no_remote"]
    )
    _, jobs = _fetch(config)

    assert sorted(job.modality or "" for job in jobs) == ["hybrid", "onsite"]
    assert all(job.location is None for job in jobs)


def test_config_parses_getonboard_source_and_builds_it() -> None:
    config = Config.model_validate({"sources": [{"type": "getonboard"}]})

    source = config.sources[0]
    assert isinstance(source, GetOnBoardSourceConfig)
    assert source.categories == ["programming", "sysadmin-devops-qa"]
    assert source.remote_modalities == ["fully_remote"]
    assert isinstance(build_source(source), GetOnBoardSource)
