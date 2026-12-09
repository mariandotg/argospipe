import asyncio
import html
import json
import re
from pathlib import Path

import httpx
import pytest
import yaml

from argospipe.config import Modality
from argospipe.core.extract import extract
from argospipe.core.models import JobRecord
from argospipe.pipeline import _record
from argospipe.sources.http import SourceHTTPClient
from argospipe.sources.lever import LeverSource, modality_from_workplace_type

ATS = Path(__file__).parent / "fixtures" / "ats"
EXPECTED_PATH = Path(__file__).parent / "fixtures" / "extract" / "expected.yaml"
EXPECTED = yaml.safe_load(EXPECTED_PATH.read_text())


def _text(value: str) -> str:
    return re.sub(r"<[^>]*>", " ", html.unescape(value))


def _job(
    title: str,
    location: str | None = None,
    description: str | None = None,
    company: str = "Fixture",
    modality: Modality | None = None,
) -> JobRecord:
    return JobRecord(
        fingerprint="fixture",
        company=company,
        title=title,
        location=location,
        modality=modality,
        description=description,
        first_seen="2026-10-01",
        last_seen="2026-10-01",
    )


def _posting(path: str, index: int) -> JobRecord:
    ats, name = path.split("/")
    body = json.loads((ATS / ats / f"{name}.json").read_text(encoding="utf-8"))
    posting = body[index] if isinstance(body, list) else body["jobs"][index]
    if ats == "greenhouse":
        content = _text(posting["content"])
        return _job(posting["title"], posting["location"]["name"], content, name)
    if ats == "ashby":
        return _job(posting["title"], posting["location"], posting["descriptionPlain"], name)
    parts = [posting["descriptionPlain"]]
    parts.extend(_text(section["content"]) for section in posting["lists"])
    parts.append(posting["additionalPlain"])
    modality = modality_from_workplace_type(posting.get("workplaceType"))
    return _job(
        posting["text"],
        posting["categories"]["location"],
        "\n".join(parts),
        name,
        modality=modality,
    )


# (posting, field) pairs whose true value the extractor cannot reach from title,
# location and description. Only that field is xfail; the others stay covered.
KNOWN_GAPS: dict[tuple[str, str], str] = {}
FIELDS = ("seniority", "modality", "stack", "lang")


def _case(key: str, field: str) -> object:
    gap = KNOWN_GAPS.get((key, field))
    marks = [pytest.mark.xfail(reason=gap, strict=True)] if gap else []
    return pytest.param(key, field, marks=marks, id=f"{key}-{field}")


def test_expected_covers_18_postings() -> None:
    assert len(EXPECTED) == 18


@pytest.mark.parametrize(
    ("key", "field"), [_case(key, field) for key in sorted(EXPECTED) for field in FIELDS]
)
def test_ats_posting(key: str, field: str) -> None:
    path, index = key.rsplit(":", 1)
    original = _posting(path, int(index))
    actual = extract(original)
    expected = EXPECTED[key][field]
    assert actual is not original
    assert original.seniority is None
    value = getattr(actual, field)
    if field == "stack":
        assert set(value) == set(expected)
    else:
        assert value == expected


@pytest.mark.parametrize(
    ("title", "location", "description", "seniority", "modality", "stack", "lang"),
    [
        (
            "Desarrollador Semi Senior Java – Remoto",  # noqa: RUF001
            None,
            None,
            "semi-senior",
            "remote",
            ["Java"],
            None,
        ),
        ("Tech Lead (Híbrido, Buenos Aires)", None, None, "lead", "hybrid", [], None),
        ("Analista Funcional", "Buenos Aires", "Inglés avanzado excluyente", None, None, [], None),
        ("Analista Funcional", None, None, None, None, [], None),
        (
            "Pasante de desarrollo",
            None,
            "Buscamos una persona para aprender con el equipo.",
            "intern",
            None,
            [],
            None,
        ),
        (
            "Developer",
            "Presencial",
            (
                "Buscamos una persona para el equipo de desarrollo de software. "
                "El trabajo requiere experiencia y conocimientos en sistemas, "
                "con tareas para nuestros clientes."
            ),
            None,
            "onsite",
            [],
            "es",
        ),
    ],
)
def test_spanish_cases(
    title: str,
    location: str | None,
    description: str | None,
    seniority: str | None,
    modality: str | None,
    stack: list[str],
    lang: str | None,
) -> None:
    actual = extract(_job(title, location, description))
    assert (actual.seniority, actual.modality, actual.stack, actual.lang) == (
        seniority,
        modality,
        stack,
        lang,
    )


@pytest.mark.parametrize("description", ["Go to market", "C-level", "React quickly"])
def test_ambiguous_words_are_not_technologies(description: str) -> None:
    assert extract(_job("Account Manager", description=description)).stack == []


@pytest.mark.parametrize(
    "description",
    [
        "Please express interest by Friday",
        "Express interest in the role today",
        "We will handle the rest of the process",
        "The internship starts in Spring 2026",
        "Spring 2026 cohort",
        "We move at a swift pace",
        "Swift response times matter",
        "Spark joy in customers",
        "Ruby red gemstones",
    ],
)
def test_common_words_are_not_technologies(description: str) -> None:
    assert extract(_job("Account Manager", description=description)).stack == []


@pytest.mark.parametrize(
    ("description", "stack"),
    [
        ("Experience with Spring Boot services", ["Spring"]),
        ("Build APIs with Express.js", ["Express"]),
        ("Design REST APIs", ["REST"]),
        ("iOS developer using Swift", ["Swift"]),
        ("Data engineer with Apache Spark", ["Spark"]),
        ("Backend developer in Ruby on Rails", ["Ruby", "Rails"]),
        ("Deploy to kubernetes and POSTGRESQL", ["Kubernetes", "PostgreSQL"]),
    ],
)
def test_technologies_with_context_match(description: str, stack: list[str]) -> None:
    assert sorted(extract(_job("Engineer", description=description)).stack) == sorted(stack)


@pytest.mark.parametrize(
    ("tag", "modality"),
    [("#LI-Remote", "remote"), ("#LI-Hybrid", "hybrid"), ("#LI-Onsite", "onsite")],
)
def test_linkedin_tags(tag: str, modality: str) -> None:
    assert extract(_job("Engineer", description=f"About us. {tag}")).modality == modality


@pytest.mark.parametrize("title", ["Backend Lead", "Lead", "Lead Backend Developer"])
def test_bare_lead_in_title(title: str) -> None:
    assert extract(_job(title)).seniority == "lead"


def test_lead_generation_is_not_lead() -> None:
    assert extract(_job("Lead Generation Specialist")).seniority is None


@pytest.mark.parametrize(
    ("description", "seniority"),
    [
        ("Buscamos un desarrollador senior para el equipo", "senior"),
        ("Buscamos una persona semi senior", "semi-senior"),
        ("Perfil semi senior con experiencia", "semi-senior"),
        ("Nivel junior, con ganas de aprender", "junior"),
    ],
)
def test_spanish_seniority_phrases(description: str, seniority: str) -> None:
    assert extract(_job("Developer", description=description)).seniority == seniority


def test_remote_and_hybrid_in_description_is_ambiguous() -> None:
    description = "This is a remote role. We also run a hybrid model in some cities."
    assert extract(_job("Developer", description=description)).modality is None


def test_location_settles_remote_and_hybrid_mentions() -> None:
    description = "This is a remote role. We also run a hybrid model in some cities."
    assert extract(_job("Developer", "Hybrid, Madrid", description)).modality == "hybrid"


def test_existing_fields_are_preserved() -> None:
    job = _job("Engineer", description="Remote work with Python")
    job.seniority = "senior"
    job.stack = ["Custom"]
    assert extract(job).seniority == "senior"
    assert extract(job).stack == ["Custom"]


def test_employer_name_is_not_its_own_technology() -> None:
    job = _job(
        "Backend Engineer", description="Build GitLab features in Go and Ruby.", company="GitLab"
    )
    assert "GitLab" not in extract(job).stack


def test_title_does_not_lend_context_to_another_line() -> None:
    job = _job("Backend Engineer", description="Go to market with our sales team.")
    assert "Go" not in extract(job).stack


@pytest.mark.parametrize(
    ("key", "expected_modality"),
    [
        ("lever/dlocal:0", "hybrid"),
        ("lever/dlocal:1", "hybrid"),
        ("lever/dlocal:2", "hybrid"),
        ("lever/yuno:2", "remote"),
    ],
)
def test_lever_fixture_modality_via_source_and_pipeline(
    key: str, expected_modality: Modality
) -> None:
    path, index_s = key.rsplit(":", 1)
    slug = path.split("/", 1)[1]
    index = int(index_s)
    fixture = (ATS / "lever" / f"{slug}.json").read_bytes()

    async def fetch_one() -> None:
        transport = httpx.MockTransport(lambda _: httpx.Response(200, content=fixture))
        async with SourceHTTPClient(transport=transport) as client:
            jobs = await LeverSource(slug, client=client).fetch()
        raw = jobs[index]
        assert raw.modality == expected_modality
        job = extract(_record(raw, "2026-10-01"))
        assert job.modality == expected_modality

    asyncio.run(fetch_one())


_LANGUAGE_TEXTS = {
    "es": (
        "Buscamos una persona para el equipo de desarrollo. Tendrás experiencia con "
        "bases de datos y conocimientos de APIs. Es un trabajo en nuestra empresa "
        "con los clientes y su equipo, para que se sienta como en casa."
    ),
    "pt": (
        "Estamos procurando uma pessoa para a nossa equipe de desenvolvimento. "
        "Você terá experiência com bancos de dados e conhecimentos de APIs. "
        "É um trabalho na empresa, com os clientes, para que você se sinta em casa "
        "e não precise trabalhar sozinho."
    ),
    "fr": (
        "Nous recherchons une personne pour notre équipe de développement. "
        "Vous avez de l'expérience avec les bases de données et des connaissances "
        "des API. C'est un poste dans une entreprise qui est proche de ses clients "
        "et vous travaillez avec notre équipe."
    ),
    "en": (
        "We are looking for a person to join our team. You will have experience "
        "with databases and the APIs that we use. This is a role in a company that "
        "is close to its customers, and you will work with the team."
    ),
}


@pytest.mark.parametrize("lang", ["es", "pt", "fr", "en"])
def test_language_is_distinguished(lang: str) -> None:
    assert extract(_job("Developer", description=_LANGUAGE_TEXTS[lang])).lang == lang
