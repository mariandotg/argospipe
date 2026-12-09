import asyncio
import json
from pathlib import Path

import httpx
import pytest

from argospipe.config import Modality
from argospipe.sources.base import RawJob
from argospipe.sources.http import SourceHTTPClient
from argospipe.sources.manatal import ManatalSource, modality_from_text

FIXTURES = Path(__file__).parent / "fixtures" / "manatal"


def _client(handler: httpx.MockTransport) -> SourceHTTPClient:
    return SourceHTTPClient(transport=handler)


def _fetch(source: ManatalSource) -> list[RawJob]:
    return asyncio.run(source.fetch())


def test_recorded_board_maps_jobs() -> None:
    body = (FIXTURES / "darwoft.json").read_bytes()
    original = json.loads(body)
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, content=body)

    jobs = _fetch(ManatalSource("darwoft", "Darwoft", client=_client(httpx.MockTransport(respond))))

    assert urls == ["https://www.careers-page.com/api/v1.0/c/darwoft/jobs/"]
    assert len(jobs) == len(original["results"]) == 9
    first, raw = jobs[0], original["results"][0]
    assert first.title == raw["position_name"]
    assert first.company == "Darwoft"
    assert first.url == f"https://www.careers-page.com/darwoft/job/{raw['hash']}"
    assert first.external_id == str(raw["id"])
    assert first.source == "manatal:darwoft"
    assert first.location == "Córdoba, Córdoba Province, Argentina"
    assert first.modality == "remote"
    assert first.description and "<p>" not in first.description
    assert jobs[-1].location is None


def test_follows_next_until_exhausted() -> None:
    page1 = (FIXTURES / "inclusioncloud_page1.json").read_bytes()
    page2 = (FIXTURES / "inclusioncloud_page2.json").read_bytes()
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, content=page2 if "page=2" in str(request.url) else page1)

    source = ManatalSource("inclusioncloud", client=_client(httpx.MockTransport(respond)))
    jobs = _fetch(source)

    assert len(urls) == 2
    assert urls[1].endswith("/inclusioncloud/jobs/?page=2")
    assert len(jobs) == 5
    assert len({j.external_id for j in jobs}) == 5
    assert jobs[0].company == "inclusioncloud"


def test_page_cap_stops_a_runaway_next_chain(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("argospipe.sources.manatal.MAX_PAGES", 3)
    monkeypatch.setattr("argospipe.sources.manatal.PAGE_PAUSE", 0)
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json={"count": 99, "next": "https://www.careers-page.com/x?page=n", "results": []}
        )

    _fetch(ManatalSource("loop", client=_client(httpx.MockTransport(respond))))

    assert calls == 3
    assert "stopped after 3 pages" in caplog.text


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        ("Backend Engineer · Remoto · LATAM", "", "remote"),
        ("Backend Engineer", "Modalidad: remote friendly", "remote"),
        ("Backend Engineer · Híbrido", "100% remoto", "hybrid"),
        ("Backend Engineer · Remoto", "Modalidad híbrida, 2 días en oficina", "hybrid"),
        ("Backend Engineer", "Esquema híbrido, algunos días remoto", "hybrid"),
        ("Backend Engineer", "Trabajo presencial en Buenos Aires", "onsite"),
        ("Backend Engineer", "On-site in Córdoba", "onsite"),
        ("Backend Engineer", "Stack Java y Spring", None),
        ("Backend Engineer", "", None),
    ],
)
def test_modality_from_text(title: str, description: str, expected: Modality | None) -> None:
    assert modality_from_text(title, description) == expected


def test_no_warning_when_last_allowed_page_has_no_next(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("argospipe.sources.manatal.MAX_PAGES", 3)
    monkeypatch.setattr("argospipe.sources.manatal.PAGE_PAUSE", 0)
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        next_url = "https://www.careers-page.com/x?page=n" if calls < 3 else None
        return httpx.Response(200, json={"count": 30, "next": next_url, "results": []})

    _fetch(ManatalSource("exact", client=_client(httpx.MockTransport(respond))))

    assert calls == 3
    assert "stopped after" not in caplog.text
