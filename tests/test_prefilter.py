import pytest

from argospipe.config import Preferences
from argospipe.core.models import JobRecord
from argospipe.core.prefilter import prefilter


def job(**overrides: object) -> JobRecord:
    return JobRecord.model_validate(
        {
            "fingerprint": "job-1",
            "company": "Acme",
            "title": "Backend Engineer",
            "first_seen": "2026-10-01",
            "last_seen": "2026-10-01",
            **overrides,
        }
    )


@pytest.mark.parametrize(
    ("changes", "preferences", "reason"),
    [
        ({"seniority": "junior"}, Preferences(min_seniority="senior"), "Seniority junior"),
        ({"modality": "onsite"}, Preferences(modalities=["remote"]), "Modality onsite"),
        (
            {"location": "Bogotá, Colombia"},
            Preferences(countries=["Argentina"]),
            "outside preferred countries",
        ),
        (
            {"company": "Ácme S.A."},
            Preferences(excluded_companies=["ACME"]),
            "Company Ácme S.A. is excluded",
        ),
    ],
)
def test_each_rule_discards_with_reason(
    changes: dict[str, object], preferences: Preferences, reason: str
) -> None:
    kept, discards = prefilter([job(**changes)], preferences)

    assert kept == []
    assert len(discards) == 1
    assert discards[0].stage == "prefiltered_out"
    assert reason in discards[0].reasons[0]


def test_location_matches_country_without_case_or_accents() -> None:
    offer = job(location="Bogotá, Colombia")
    assert prefilter([offer], Preferences(countries=["colómbia"])) == ([offer], [])


def test_country_match_uses_word_boundaries() -> None:
    offer = job(location="New Zealand")
    assert prefilter([offer], Preferences(countries=["land"]))[0] == []


def test_unknown_fields_do_not_discard() -> None:
    offer = job(company="", location=None, modality=None, seniority=None, stack=[])
    preferences = Preferences(
        min_seniority="senior",
        modalities=["remote"],
        countries=["Argentina"],
        excluded_companies=["Acme"],
    )
    assert prefilter([offer], preferences) == ([offer], [])


def test_remote_job_without_location_passes_country_rule() -> None:
    offer = job(modality="remote", location=None)
    assert prefilter([offer], Preferences(countries=["Argentina"])) == ([offer], [])


def test_multiple_reasons_are_collected_in_one_discard() -> None:
    offer = job(
        company="Acme",
        location="Chile",
        modality="onsite",
        seniority="junior",
    )
    _, discards = prefilter(
        [offer],
        Preferences(
            min_seniority="senior",
            modalities=["remote"],
            countries=["Argentina"],
            excluded_companies=["Acme"],
        ),
    )
    assert len(discards) == 1
    assert len(discards[0].reasons) == 4


def test_empty_preferences_keep_everything_in_input_order() -> None:
    jobs = [job(fingerprint="one", stack=["Python"]), job(fingerprint="two")]
    assert prefilter(jobs, Preferences()) == (jobs, [])


def test_stack_with_nothing_in_common_is_discarded() -> None:
    kept, discards = prefilter(
        [job(stack=["Go", "Rust"])], Preferences(), profile_stack=["Java", "Spring"]
    )

    assert kept == []
    assert "shares nothing" in discards[0].reasons[0]


def test_generic_technologies_are_not_named_in_the_discard_reason() -> None:
    kept, discards = prefilter(
        [job(stack=["Git", "Go", "Rust"])], Preferences(), profile_stack=["Java"]
    )

    assert kept == []
    assert "Go, Rust" in discards[0].reasons[0]
    assert "Git" not in discards[0].reasons[0]


@pytest.mark.parametrize(
    ("job_stack", "profile_stack"),
    [
        ([], ["Java"]),
        (["Go"], []),
        (["Go"], None),
        (["java"], ["Java"]),
        (["Git"], ["Java"]),
        (["Git", "Linux", "SQL"], ["Java"]),
        (["Go"], ["Java"]),
        (["Java", "Git"], ["Java"]),
        (["Git", "Go", "Rust"], ["Git", "Go"]),
    ],
)
def test_stack_rule_passes_when_unknown_or_overlapping(
    job_stack: list[str], profile_stack: list[str] | None
) -> None:
    kept, discards = prefilter([job(stack=job_stack)], Preferences(), profile_stack=profile_stack)

    assert len(kept) == 1
    assert discards == []


def test_c_family_languages_do_not_match_each_other() -> None:
    kept, discards = prefilter([job(stack=["C++", "C"])], Preferences(), profile_stack=["C#"])

    assert kept == []
    assert len(discards) == 1


def test_max_age_discards_old_posts_and_keeps_fresh_or_undated() -> None:
    from datetime import date

    old = job(fingerprint="old", posted_at="2026-11-20")
    fresh = job(fingerprint="fresh", posted_at="2026-12-08")
    undated = job(fingerprint="undated", first_seen="2026-12-08T10:00:00+00:00")

    kept, discards = prefilter(
        [old, fresh, undated], Preferences(max_age_days=3), today=date(2026, 12, 9)
    )

    assert [j.fingerprint for j in kept] == ["fresh", "undated"]
    assert discards[0].fingerprint == "old"
    assert discards[0].reasons == ["Posted 19 days ago, older than 3"]


def test_max_age_uses_first_seen_when_the_post_has_no_date() -> None:
    from datetime import date

    undated = job(fingerprint="undated", first_seen="2026-11-01T10:00:00+00:00")

    kept, discards = prefilter([undated], Preferences(max_age_days=7), today=date(2026, 12, 9))

    assert kept == []
    assert discards[0].reasons == ["First seen 38 days ago, older than 7"]


def test_without_max_age_old_posts_pass() -> None:
    from datetime import date

    old = job(posted_at="2025-01-01")
    assert prefilter([old], Preferences(), today=date(2026, 12, 9)) == ([old], [])


@pytest.mark.parametrize("code", ["AR", "ar"])
@pytest.mark.parametrize("location", ["Argentina", "Córdoba, Argentina", "Buenos Aires, AR"])
def test_two_letter_country_code_keeps_offers_in_that_country(code: str, location: str) -> None:
    offer = job(location=location)
    assert prefilter([offer], Preferences(countries=[code])) == ([offer], [])


@pytest.mark.parametrize(("code", "location"), [("AR", "Germany"), ("DE", "Rio de Janeiro")])
def test_two_letter_country_code_discards_other_countries(code: str, location: str) -> None:
    kept, discards = prefilter([job(location=location)], Preferences(countries=[code]))

    assert kept == []
    assert discards[0].reasons == [f"Location {location} is outside preferred countries"]


def test_country_code_treats_a_remote_location_like_the_country_name() -> None:
    offer = job(location="Remote")
    assert prefilter([offer], Preferences(countries=["AR"])) == prefilter(
        [offer], Preferences(countries=["Argentina"])
    )


@pytest.mark.parametrize("country", ["AR", "Argentina"])
@pytest.mark.parametrize(
    "location", ["Remote", "Fully Remote", "100% Remote", "Remote job", "Remote (Worldwide)"]
)
def test_remote_location_without_a_country_passes_country_rule(country: str, location: str) -> None:
    offer = job(location=location)
    assert prefilter([offer], Preferences(countries=[country])) == ([offer], [])


@pytest.mark.parametrize("country", ["AR", "Argentina"])
@pytest.mark.parametrize(
    "location",
    ["Remote, Germany", "Remote - Germany", "Remote; Germany", "Remote, USA", "Worldwide"],
)
def test_location_beyond_bare_remote_still_needs_a_preferred_country(
    country: str, location: str
) -> None:
    kept, discards = prefilter([job(location=location)], Preferences(countries=[country]))

    assert kept == []
    assert discards[0].reasons == [f"Location {location} is outside preferred countries"]
