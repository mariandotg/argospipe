from typing import Literal, cast
from urllib.parse import parse_qs, urlsplit

from argospipe.config import Region


class UnsupportedURLError(ValueError):
    """The URL does not point to a supported ATS job board."""


_ATS_HOSTS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "boards.eu.greenhouse.io": "greenhouse",
    "job-boards.eu.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.eu.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
}
_ATS_SUFFIXES = {
    ".bamboohr.com": "bamboohr",
    ".recruitee.com": "recruitee",
}
_RESERVED_SUBDOMAINS = {"www", "api", "app"}

AtsName = Literal["greenhouse", "lever", "ashby", "bamboohr", "recruitee"]


def detect(url: str) -> tuple[AtsName, str, Region | None]:
    """Return the ATS, board slug and hosting region from a supported careers URL."""
    candidate = url.strip()
    if not candidate:
        raise UnsupportedURLError("Unsupported careers URL: URL is empty.")
    if "://" not in candidate:
        candidate = f"https://{candidate.lstrip('/')}"

    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname
    except ValueError as exc:
        raise UnsupportedURLError(f"Unsupported careers URL: {url!r}.") from exc

    if parsed.scheme.lower() not in {"http", "https"} or host is None:
        raise UnsupportedURLError(f"Unsupported careers URL: {url!r}.")

    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    ats = _ATS_HOSTS.get(host)
    slug = next((part for part in parsed.path.split("/") if part), None)
    if ats == "greenhouse" and slug == "embed":
        slug = next(iter(parse_qs(parsed.query).get("for", [])), None)
    for suffix, suffix_ats in _ATS_SUFFIXES.items():
        label = host.removesuffix(suffix)
        if label != host and "." not in label and label not in _RESERVED_SUBDOMAINS:
            ats, slug = suffix_ats, label
    if ats is None or slug is None:
        supported_hosts = ", ".join([*_ATS_HOSTS, *(f"*{suffix}" for suffix in _ATS_SUFFIXES)])
        raise UnsupportedURLError(
            f"Unsupported careers URL: {url!r}. Use a job board on {supported_hosts}."
        )

    region: Region | None = "eu" if ".eu." in host and ats in {"greenhouse", "lever"} else None
    return cast(AtsName, ats), slug, region
