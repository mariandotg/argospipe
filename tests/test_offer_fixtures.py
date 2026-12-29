"""Real Argos offers (RawJob JSON) checked against proposed values (.expected.yaml)."""

import json
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml

from argospipe.config import Modality, Seniority
from argospipe.core.extract import _dictionary, extract
from argospipe.pipeline import _record
from argospipe.sources.base import RawJob

OFFERS = Path(__file__).parent / "fixtures" / "offers"
SLUGS = sorted(path.stem for path in OFFERS.glob("*.json"))
FIELDS = ("seniority", "modality", "stack", "lang")

# (offer, field) pairs where extract() differs from the proposed value today.
KNOWN_GAPS: dict[tuple[str, str], str] = {
    ("accionait-ssr-node", "stack"): (
        "'GitHub Copilot' counts as GitHub; bare 'Express' is alias_only"
    ),
    ("commandlink-principal", "stack"): "'services in Go' has no technology word close enough",
    ("coyan-fullstack", "seniority"): (
        "'Seniority: Senior' and 'Desarrollador Full-Stack Senior' are not read"
    ),
    ("coyan-fullstack", "stack"): "'React Native' also matches React",
    ("epam-lead-java", "stack"): "'GitHub Copilot' counts as GitHub; 'MS SQL' counts as SQL",
    ("imagemaker-architect", "seniority"): "'Seniority — Senior' is not read",
    ("kissmyapps-payment-lead", "lang"): "Ukrainian is not a supported language",
    ("rewe-lead", "modality"): (
        "'remote working options' reads as remote; the role is flexible/hybrid"
    ),
    ("santander-ssr-ai", "modality"): "'modelo híbrido' is not evidence in the description",
    ("santander-ssr-ai", "stack"): (
        "Angular comes from company boilerplate; 'React para' lacks context"
    ),
    ("satoshitango-backend", "stack"): "'GitHub Copilot' counts as GitHub",
    ("vertex-se3", "stack"): "bare 'Nest' and 'Express' are not matched",
}


def _raw(slug: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((OFFERS / f"{slug}.json").read_text(encoding="utf-8"))
    return data


def _expected(slug: str) -> dict[str, Any]:
    text = (OFFERS / f"{slug}.expected.yaml").read_text(encoding="utf-8")
    data: dict[str, Any] = yaml.safe_load(text)
    return data


def test_there_are_20_distinct_offers() -> None:
    assert len(SLUGS) == 20
    assert len({_raw(slug)["url"] for slug in SLUGS}) == 20
    assert len(list(OFFERS.glob("*.expected.yaml"))) == 20


@pytest.mark.parametrize("slug", SLUGS)
def test_offer_is_a_raw_job(slug: str) -> None:
    data = _raw(slug)
    assert set(data) <= set(RawJob.model_fields)
    assert not RawJob.model_validate(data).missing_description


@pytest.mark.parametrize("slug", SLUGS)
def test_expected_values_are_well_formed(slug: str) -> None:
    expected = _expected(slug)
    assert set(expected) == {*FIELDS, "country"}
    assert expected["seniority"] in (None, *get_args(Seniority))
    assert expected["modality"] in (None, *get_args(Modality))
    country = expected["country"]
    assert country is None or (len(country) == 2 and country.isupper())
    assert set(expected["stack"]) <= set(_dictionary().technologies)
    assert expected["lang"] in ("es", "en", "pt", "fr", "uk")


@pytest.mark.parametrize(("field", "minimum"), [("seniority", 4), ("country", 5), ("lang", 2)])
def test_offers_are_varied(field: str, minimum: int) -> None:
    assert len({_expected(slug)[field] for slug in SLUGS}) >= minimum


def _case(slug: str, field: str) -> object:
    gap = KNOWN_GAPS.get((slug, field))
    marks = [pytest.mark.xfail(reason=gap, strict=True)] if gap else []
    return pytest.param(slug, field, marks=marks, id=f"{slug}-{field}")


# country has no case here: extract() does not produce it.
@pytest.mark.parametrize(
    ("slug", "field"), [_case(slug, field) for slug in SLUGS for field in FIELDS]
)
def test_extract_on_real_offer(slug: str, field: str) -> None:
    job = extract(_record(RawJob.model_validate(_raw(slug)), "2026-12-29"))
    value = getattr(job, field)
    expected = _expected(slug)[field]
    if field == "stack":
        assert set(value) == set(expected)
    else:
        assert value == expected
