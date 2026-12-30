import pytest

from argospipe.sources.detect import UnsupportedURLError, detect


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("boards.greenhouse.io/acme", ("greenhouse", "acme", None)),
        (
            "https://boards.greenhouse.io/acme/jobs/123?gh_jid=123/",
            ("greenhouse", "acme", None),
        ),
        ("www.job-boards.greenhouse.io/acme/", ("greenhouse", "acme", None)),
        ("jobs.lever.co/acme", ("lever", "acme", None)),
        ("https://jobs.lever.co/acme/jobs/123?source=careers", ("lever", "acme", None)),
        ("www.jobs.eu.lever.co/acme/", ("lever", "acme", "eu")),
        ("https://jobs.eu.lever.co/acme", ("lever", "acme", "eu")),
        ("https://boards.greenhouse.io/embed/job_board?for=acme", ("greenhouse", "acme", None)),
        ("boards.greenhouse.io/embed/job_board/js?for=acme&b=x", ("greenhouse", "acme", None)),
        ("https://boards.eu.greenhouse.io/acme", ("greenhouse", "acme", "eu")),
        ("https://job-boards.eu.greenhouse.io/acme/jobs/123", ("greenhouse", "acme", "eu")),
        (
            "https://job-boards.eu.greenhouse.io/embed/job_board?for=acme",
            ("greenhouse", "acme", "eu"),
        ),
        ("jobs.ashbyhq.com/acme", ("ashby", "acme", None)),
        ("https://www.jobs.ashbyhq.com/acme/jobs/123/", ("ashby", "acme", None)),
        ("jobs.ashbyhq.com/acme?department=engineering", ("ashby", "acme", None)),
        ("parser.bamboohr.com/careers", ("bamboohr", "parser", None)),
        ("https://Parser.BambooHR.com/careers/122?source=x", ("bamboohr", "parser", None)),
        ("https://somniosoftware.recruitee.com", ("recruitee", "somniosoftware", None)),
        (
            "somniosoftware.recruitee.com/o/senior-net-developer",
            ("recruitee", "somniosoftware", None),
        ),
    ],
)
def test_detect_supported_urls(url: str, expected: tuple[str, str, str | None]) -> None:
    assert detect(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://boards.greenhouse.io/",
        "https://boards.greenhouse.io/embed/job_board",
        "https://boards.greenhouse.io/embed/job_board?for=",
        "https://boards.greenhouse.io.attacker.example/acme",
        "https://example.com/acme",
        "ftp://jobs.lever.co/acme",
        "https://jobs.ashbyhq.com",
        "https://www.bamboohr.com/careers",
        "https://api.recruitee.com/offers",
        "https://a.b.recruitee.com",
        "https://recruitee.com/acme",
        "https://acme.recruitee.com.attacker.example",
    ],
)
def test_detect_rejects_unsupported_urls(url: str) -> None:
    with pytest.raises(UnsupportedURLError, match="Unsupported careers URL"):
        detect(url)
