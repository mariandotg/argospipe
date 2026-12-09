import asyncio
from pathlib import Path

import httpx
import pytest

from argospipe.config import Config, EpamSourceConfig
from argospipe.pipeline import build_source
from argospipe.sources import epam
from argospipe.sources.epam import EpamSource
from argospipe.sources.http import SourceHTTPClient

FIXTURES = Path(__file__).parent / "fixtures" / "epam"
ARGENTINA_REMOTE = [
    "blt01n0gaenralvmffs",
    "blt061l8dlwt546jp8v",
    "blt3rqkh8b8e3aijesa",
    "blt3vozkkhddqwa97es",
]


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epam, "PAGE_PAUSE", 0)


def _fetch(config: EpamSourceConfig) -> tuple[list[httpx.Request], list]:  # type: ignore[type-arg]
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        page = int(request.url.params["from"]) // 50 + 1
        return httpx.Response(200, content=(FIXTURES / f"search_p{page}.json").read_bytes())

    async def run() -> list:  # type: ignore[type-arg]
        async with SourceHTTPClient(transport=httpx.MockTransport(respond)) as client:
            return await EpamSource(config, client=client).fetch()

    return requests, asyncio.run(run())


def test_keeps_only_remote_jobs_listing_the_country_and_dedups_by_uid() -> None:
    requests, jobs = _fetch(EpamSourceConfig())

    assert [(r.url.params["from"], r.url.params["size"]) for r in requests] == [
        ("0", "50"),
        ("50", "50"),
    ]
    assert [job.external_id for job in jobs] == ARGENTINA_REMOTE


def test_country_is_configurable() -> None:
    _, jobs = _fetch(EpamSourceConfig(country="Mexico"))

    assert {job.external_id for job in jobs} == {
        "blt01n0gaenralvmffs",
        "blt02x33fih5b6l08bb",
        "blt3rqkh8b8e3aijesa",
        "blt3vozkkhddqwa97es",
        "blt3uh8te89xdtemmw3",
    }


def test_maps_fields_and_full_description() -> None:
    _, jobs = _fetch(EpamSourceConfig())

    job = jobs[0]
    assert job.title == "Senior SRE / AI Ops Engineer"
    assert job.company == "EPAM"
    assert job.source == "epam"
    assert job.modality == "remote"
    assert job.posted_at == "2026-12-09"
    assert job.location is not None and "Argentina" in job.location
    assert job.url == (
        "https://careers.epam.com/en/vacancy/senior-sre-ai-ops-engineer-blt01n0gaenralvmffs_en"
    )
    assert job.description is not None
    assert "Skills: Generative AI Operations, AIOps, Azure DevOps" in job.description
    assert "We are building a Senior SRE" in job.description
    assert "Responsibilities\n- Lead multi-cloud integration" in job.description
    assert "Requirements\n- Proven track record" in job.description
    assert "About the project\n- Retail platform modernisation" in job.description
    assert "About the customer" not in job.description
    assert "<" not in job.description and "&#x" not in job.description


def test_build_source_and_config_parse_epam() -> None:
    config = Config.model_validate({"sources": [{"type": "epam"}]})

    assert config.sources == [EpamSourceConfig()]
    assert isinstance(build_source(config.sources[0]), EpamSource)


def test_paginates_until_total_and_warns_when_the_safety_cap_is_hit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(epam, "PAGE_SIZE", 1)
    offsets: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        offsets.append(request.url.params["from"])
        return httpx.Response(200, json={"data": {"total": 5, "jobs": [{"uid": "x"}]}})

    async def run() -> None:
        async with SourceHTTPClient(transport=httpx.MockTransport(respond)) as client:
            await EpamSource(EpamSourceConfig(), client=client).fetch()

    asyncio.run(run())
    assert offsets == ["0", "1", "2", "3", "4"]
    assert "stopped after" not in caplog.text

    offsets.clear()
    monkeypatch.setattr(epam, "MAX_PAGES", 3)
    asyncio.run(run())
    assert offsets == ["0", "1", "2"]
    assert "stopped after 3 pages" in caplog.text
