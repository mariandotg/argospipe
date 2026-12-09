from argospipe.config import CandidateProfile
from argospipe.core.models import JobRecord
from argospipe.core.rank import rank


def job(fingerprint: str, **overrides: object) -> JobRecord:
    return JobRecord.model_validate(
        {
            "fingerprint": fingerprint,
            "company": "Acme",
            "title": "Designer",
            "first_seen": "2026-10-01",
            "last_seen": "2026-10-01",
            **overrides,
        }
    )


def test_rank_uses_stack_role_and_seniority() -> None:
    profile = CandidateProfile(roles=["Backend Engineer"], stack=["Python"], seniority="senior")
    low = job("low", title="Designer", stack=["Figma"], seniority="junior")
    role = job("role", title="Backend Engineer", seniority="junior")
    stack = job("stack", stack=["PYTHON"], seniority="junior")
    close = job("close", stack=["Python"], title="Backend Engineer", seniority="senior")

    top, ranked_out = rank([low, role, stack, close], profile, 2)

    assert top == [close, stack]
    assert [discard.fingerprint for discard in ranked_out] == ["role", "low"]
    assert all(discard.stage == "ranked_out" for discard in ranked_out)
    assert all(discard.reasons[0].startswith("score ") for discard in ranked_out)
    assert all(discard.reasons[0].endswith("below top 2") for discard in ranked_out)


def test_ties_keep_input_order() -> None:
    jobs = [job("first"), job("second"), job("third")]
    top, ranked_out = rank(jobs, CandidateProfile(), 1)
    assert top == [jobs[0]]
    assert [discard.fingerprint for discard in ranked_out] == ["second", "third"]


def test_limit_larger_than_input_keeps_all() -> None:
    jobs = [job("first"), job("second")]
    assert rank(jobs, CandidateProfile(), 5) == (jobs, [])


def test_c_family_languages_are_distinct_when_ranking() -> None:
    profile = CandidateProfile(stack=["C#"])
    cpp, csharp = job("cpp", stack=["C++"]), job("csharp", stack=["C#"])

    top, _ = rank([cpp, csharp], profile, limit=1)

    assert [j.fingerprint for j in top] == ["csharp"]


def test_normalize_stack_keeps_symbols() -> None:
    from argospipe.core.normalize import normalize_stack

    assert normalize_stack(["C", "C++", "C#", ".NET", "Node.js"]) == {
        "c",
        "c++",
        "c#",
        ".net",
        "node.js",
    }


def test_seniority_closeness_breaks_otherwise_equal_jobs() -> None:
    profile = CandidateProfile(stack=["Java"], roles=["Backend Engineer"], seniority="senior")
    far = job("far", stack=["Java"], title="Backend Engineer", seniority="junior")
    close = job("close", stack=["Java"], title="Backend Engineer", seniority="senior")

    top, _ = rank([far, close], profile, limit=1)

    assert [j.fingerprint for j in top] == ["close"]


def test_preferred_language_bonus_lifts_matching_jobs() -> None:
    from argospipe.config import Preferences

    profile = CandidateProfile(stack=["Python"])
    english = job("en", stack=["Python"], lang="en")
    spanish = job("es", stack=["Python"], lang="es")

    without, _ = rank([english, spanish], profile, 1)
    with_bonus, _ = rank([english, spanish], profile, 1, Preferences(preferred_languages=["es"]))
    other, _ = rank([english, spanish], profile, 1, Preferences(preferred_languages=["fr"]))

    assert [j.fingerprint for j in without] == ["en"]
    assert [j.fingerprint for j in with_bonus] == ["es"]
    assert [j.fingerprint for j in other] == ["en"]


def test_job_over_application_threshold_is_penalized() -> None:
    profile = CandidateProfile(stack=["Python"])
    crowded = job("crowded", stack=["Python"], applications_count=1200)
    quiet = job("quiet", stack=["Python"], applications_count=40)
    unknown = job("unknown", stack=["Python"])

    top, _ = rank([crowded, quiet, unknown], profile, limit=2)

    assert [j.fingerprint for j in top] == ["quiet", "unknown"]


def test_application_threshold_is_configurable_and_inclusive() -> None:
    profile = CandidateProfile(stack=["Python"])
    at_limit = job("at_limit", stack=["Python"], applications_count=300)
    over = job("over", stack=["Python"], applications_count=301)

    top, _ = rank([over, at_limit], profile, limit=1)
    assert [j.fingerprint for j in top] == ["at_limit"]

    top, _ = rank([over, at_limit], profile, limit=1, max_applications=1000)
    assert [j.fingerprint for j in top] == ["over"]
