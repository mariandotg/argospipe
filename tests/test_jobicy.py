import asyncio
from pathlib import Path

import httpx
import pytest

from argospipe.config import Config, JobicySourceConfig
from argospipe.pipeline import build_source
from argospipe.sources import jobicy
from argospipe.sources.http import SourceHTTPClient
from argospipe.sources.jobicy import JobicySource

FIXTURES = Path(__file__).parent / "fixtures" / "jobicy"


def _stub(name: str, title: str | None = None) -> dict[str, object]:
    return {
        "id": 1,
        "url": f"https://jobicy.com/jobs/{name}",
        "jobTitle": title or name,
        "companyName": "Acme",
        "jobGeo": "LATAM",
        "jobDescription": "<p>text</p>",
        "pubDate": "2026-12-01T03:00:00+00:00",
    }


def _run(config: JobicySourceConfig, respond: httpx.MockTransport) -> list:  # type: ignore[type-arg]
    async def run() -> list:  # type: ignore[type-arg]
        async with SourceHTTPClient(transport=respond) as client:
            return await JobicySource(config, client=client).fetch()

    return asyncio.run(run())


def _fixture_fetch() -> tuple[list[httpx.Request], list]:  # type: ignore[type-arg]
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        name = "page2.json" if "cursor" in request.url.params else "page1.json"
        return httpx.Response(200, content=(FIXTURES / name).read_bytes())

    return requests, _run(JobicySourceConfig(), httpx.MockTransport(respond))


def test_requests_configured_filters_and_follows_cursor() -> None:
    requests, _ = _fixture_fetch()

    assert [r.url.params.get("cursor") for r in requests] == [None, "cursor-page-2"]
    assert str(requests[0].url).startswith("https://jobicy.com/api/jobs?")
    for request in requests:
        assert request.url.params["geo"] == "argentina,latam"
        assert request.url.params["industry"] == "engineering"
        assert request.url.params["level"] == "senior"
        assert request.url.params["count"] == "100"


def test_drops_translation_review_titles() -> None:
    _, jobs = _fixture_fetch()

    titles = [job.title for job in jobs]
    assert len(titles) == 8
    assert not [t for t in titles if t.startswith("English to")]
    assert "Siena - Fullstack Engineer" in titles


def test_keeps_titles_that_only_mention_english() -> None:
    page = {
        "hasMore": False,
        "nextCursor": None,
        "jobs": [_stub("a", "Senior Engineer, English to Spanish Localization Tools")],
    }
    jobs = _run(
        JobicySourceConfig(),
        httpx.MockTransport(lambda r: httpx.Response(200, json=page)),
    )

    assert len(jobs) == 1


def test_maps_fields_with_jobicy_page_as_url_and_external_id() -> None:
    _, jobs = _fixture_fetch()

    job = jobs[0]
    assert job.title == "Senior Software Engineer"
    assert job.company == "Doximity"
    assert job.source == "jobicy"
    assert job.source_name == "Jobicy"
    assert job.modality == "remote"
    assert job.url == "https://jobicy.com/jobs/168215-senior-software-engineer-36"
    assert job.external_id == job.url
    assert job.location == "LATAM, Canada, USA"
    assert job.posted_at == "2026-12-09"
    assert job.description is not None
    assert "<" not in job.description and "Doximity" in job.description


def test_pages_until_cursor_is_null_and_warns_at_safety_cap(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(jobicy, "MAX_PAGES", 2)
    monkeypatch.setattr(jobicy, "PAGE_PAUSE", 0)

    def respond(request: httpx.Request) -> httpx.Response:
        n = len(request.url.params.get("cursor", ""))
        return httpx.Response(
            200,
            json={"hasMore": True, "nextCursor": "c" * (n + 1), "jobs": [_stub(f"j{n}")]},
        )

    with caplog.at_level("WARNING"):
        jobs = _run(JobicySourceConfig(), httpx.MockTransport(respond))

    assert len(jobs) == 2
    assert "Jobicy" in caplog.text


def test_build_source_and_config_parse_jobicy() -> None:
    config = Config.model_validate({"sources": [{"type": "jobicy"}]})

    assert config.sources == [JobicySourceConfig()]
    assert isinstance(build_source(config.sources[0]), JobicySource)
