import re
from pathlib import Path

import pytest

from argospipe.core.models import (
    Discard,
    JobRecord,
    OfferLink,
    RunMatch,
    RunResult,
    SourceStatus,
)
from argospipe.core.schemas import ApplicationKit, FitReason, MatchResult
from argospipe.report.render import render


def _job(title: str, url: str | None = None, lang: str | None = None) -> JobRecord:
    return JobRecord(
        title=title,
        fingerprint=f"fp-{title}",
        company="Acme",
        first_seen="2026-10-01",
        last_seen="2026-10-01",
        url=url,
        lang=lang,
    )


def _match(title: str, score: int, url: str | None = None) -> RunMatch:
    return RunMatch(
        job=_job(title, url),
        result=MatchResult(
            score=score,
            seniority_match="match",
            remote_eligible="yes",
            summary=f"Summary for {title}",
            fit_reasons=[FitReason(reason="Stack", evidence="Python")],
        ),
    )


def _sample_result() -> RunResult:
    return RunResult(
        run_id=1,
        started_at="2026-10-01T12:00:00Z",
        finished_at="2026-10-01T12:05:00Z",
        new_count=10,
        discarded_count=3,
        missing_description_count=1,
        matched_count=4,
        tokens_in=1000,
        tokens_out=200,
        cost_usd=0.0123,
        matches=[
            _match("High", 85, url="https://example.com/high"),
            _match("Mid", 70),
            _match("Low", 50),
        ],
        discards=[
            Discard(fingerprint="fp-a", stage="prefiltered_out", reasons=["remote only"]),
            Discard(fingerprint="fp-b", stage="ranked_out", reasons=["low rank"]),
        ],
        sources=[
            SourceStatus(name="greenhouse", ok=True, fetched=5),
            SourceStatus(name="broken", ok=False, error="timeout", fetched=0),
        ],
    )


def test_recommended_split_and_order(tmp_path: Path) -> None:
    out = render(_sample_result(), tmp_path / "report.html", threshold=70)
    html = out.read_text(encoding="utf-8")

    recommended_pos = html.index("Recommended (score ≥ 70)")
    below_pos = html.index("Below threshold")
    discards_pos = html.index("Discards")
    assert recommended_pos < below_pos < discards_pos

    high_pos = html.index("High")
    mid_pos = html.index("Mid")
    low_pos = html.index("Low")
    assert high_pos < mid_pos
    assert mid_pos < below_pos
    assert low_pos > below_pos

    assert 'href="https://example.com/high"' in html
    assert html.count('class="card"') == 3


def test_untrusted_offer_text_is_escaped(tmp_path: Path) -> None:
    evil = _match("<script>alert(1)</script>", 90)
    result = RunResult(run_id=2, started_at="2026-10-01", matches=[evil])
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_self_contained_no_external_resources(tmp_path: Path) -> None:
    html = render(_sample_result(), tmp_path / "r.html").read_text(encoding="utf-8")
    lower = html.lower()

    assert "<link" not in lower
    assert re.search(r"<script\s+src", lower) is None
    assert "@import" not in lower
    assert "url(http" not in lower


def test_empty_run_renders(tmp_path: Path) -> None:
    result = RunResult(run_id=0, started_at="2026-10-01")
    path = render(result, tmp_path / "empty.html")
    html = path.read_text(encoding="utf-8")

    assert "argospipe run #0" in html
    assert "No offers met the threshold." in html
    assert "Below threshold" not in html


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,<b>x</b>", "vbscript:x"]
)
def test_non_http_offer_urls_are_not_linked(tmp_path: Path, url: str) -> None:
    for score in (90, 10):
        result = RunResult(
            run_id=3, started_at="2026-10-01", matches=[_match("Evil", score, url=url)]
        )
        html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")
        assert "javascript:" not in html.lower()
        assert "data:text" not in html
        assert "vbscript:" not in html
        assert "Evil" in html


def test_http_offer_urls_are_linked(tmp_path: Path) -> None:
    result = RunResult(
        run_id=4,
        started_at="2026-10-01",
        matches=[_match("Good", 90, url="https://jobs.example/1")],
    )
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")
    assert (
        '<a href="https://jobs.example/1" target="_blank" rel="noopener noreferrer">Good</a>'
        in html
    )


def test_ineligible_matches_leave_the_lists_and_get_counted(tmp_path: Path) -> None:
    result = _sample_result()
    us_only = _match("US Only", 95, url="https://example.com/us")
    us_only.result.remote_eligible = "no"
    us_only.result.location_restriction = "US residents only"
    unclear = _match("Unclear", 80)
    unclear.result.remote_eligible = "unclear"
    result.matches += [us_only, unclear]

    html = render(result, tmp_path / "report.html", threshold=70).read_text(encoding="utf-8")

    recommended = html.split('id="recommended-heading"')[1].split("</section>")[0]
    ineligible = html.split('id="ineligible-heading"')[1].split("</section>")[0]
    assert "US Only" not in recommended
    assert "Not eligible by location (1)" in ineligible
    assert "US Only" in ineligible
    assert "US residents only" in ineligible
    assert "95" not in ineligible
    assert "Unclear" in recommended
    assert recommended.count("Location unclear") == 1
    assert re.search(r"<strong>1</strong><span>Not eligible by location</span>", html)


def test_ineligible_list_credits_himalayas_with_a_link(tmp_path: Path) -> None:
    page = "https://himalayas.app/companies/acme/jobs/us-only"
    us_only = _match("US Only", 95, url="https://example.com/us")
    us_only.result.remote_eligible = "no"
    result = RunResult(
        run_id=6,
        started_at="2026-10-01",
        matches=[us_only],
        links=[OfferLink(fingerprint="fp-US Only", source="himalayas", external_id=page)],
    )

    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    ineligible = html.split('id="ineligible-heading"')[1].split("</section>")[0]
    assert (
        f'via <a href="{page}" target="_blank" rel="noopener noreferrer">Himalayas</a>'
        in ineligible
    )


def test_report_without_ineligible_matches_has_no_ineligible_section(tmp_path: Path) -> None:
    html = render(_sample_result(), tmp_path / "report.html").read_text(encoding="utf-8")
    assert 'id="ineligible-heading"' not in html


def test_himalayas_offers_credit_the_board_with_a_link(tmp_path: Path) -> None:
    page = "https://himalayas.app/companies/acme/jobs/high"
    result = RunResult(
        run_id=4,
        started_at="2026-10-01",
        matches=[
            _match("High", 90, url="https://acme.example/apply"),
            _match("Low", 10, url="https://example.com/low"),
            _match("Greenhouse", 90, url="https://example.com/gh"),
        ],
        links=[
            OfferLink(fingerprint="fp-High", source="himalayas", external_id=page),
            OfferLink(fingerprint="fp-Low", source="himalayas", external_id=page + "-low"),
            OfferLink(fingerprint="fp-Greenhouse", source="greenhouse", external_id="1"),
        ],
    )
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert f'via <a href="{page}" target="_blank" rel="noopener noreferrer">Himalayas</a>' in html
    assert (
        f'via <a href="{page}-low" target="_blank" rel="noopener noreferrer">Himalayas</a>' in html
    )
    assert html.count("via <a") == 2
    assert 'href="https://acme.example/apply"' in html


def test_credit_ignores_non_http_external_ids(tmp_path: Path) -> None:
    result = RunResult(
        run_id=5,
        started_at="2026-10-01",
        matches=[_match("High", 90)],
        links=[OfferLink(fingerprint="fp-High", source="himalayas", external_id="javascript:x")],
    )
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert "via <a" not in html


def test_jobicy_offers_credit_the_board_with_a_link(tmp_path: Path) -> None:
    page = "https://jobicy.com/jobs/1-senior-engineer"
    result = RunResult(
        run_id=6,
        started_at="2026-10-01",
        matches=[_match("High", 90)],
        links=[OfferLink(fingerprint="fp-High", source="jobicy", external_id=page)],
    )
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert f'via <a href="{page}" target="_blank" rel="noopener noreferrer">Jobicy</a>' in html


def test_offer_from_two_credited_boards_shows_both_credits_in_stable_order(
    tmp_path: Path,
) -> None:
    himalayas = "https://himalayas.app/companies/acme/jobs/high"
    jobicy = "https://jobicy.com/jobs/1-high"
    result = RunResult(
        run_id=7,
        started_at="2026-10-01",
        matches=[_match("High", 90)],
        links=[
            OfferLink(fingerprint="fp-High", source="jobicy", external_id=jobicy),
            OfferLink(fingerprint="fp-High", source="himalayas", external_id=himalayas),
        ],
    )
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    first = f'via <a href="{himalayas}" target="_blank" rel="noopener noreferrer">Himalayas</a>'
    second = f'via <a href="{jobicy}" target="_blank" rel="noopener noreferrer">Jobicy</a>'
    assert first in html and second in html
    assert html.index(first) < html.index(second)


def test_kit_renders_with_copy_buttons_and_escaped_text(tmp_path: Path) -> None:
    match = _match("High", 90).model_copy(
        update={
            "kit": ApplicationKit(
                cv_variant="java",
                note="Tengo 8 años con <b>Spring</b>.",
                recruiter_message="Hola, vi la búsqueda.",
            )
        }
    )
    result = RunResult(run_id=3, started_at="2026-10-01", matches=[match, _match("Mid", 75)])

    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert html.count('class="kit"') == 1
    assert "java" in html
    assert "Tengo 8 años con &lt;b&gt;Spring&lt;/b&gt;." in html
    assert "Hola, vi la búsqueda." in html
    assert html.count('class="copy"') == 2
    assert "navigator.clipboard.writeText" in html


def test_report_shows_short_job_id_on_cards(tmp_path: Path) -> None:
    result = _sample_result()
    result.matches[0].job.fingerprint = "0123456789abcdef"
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")
    assert '<code class="job-id">01234567</code>' in html
    assert "0123456789abcdef" not in html


def test_report_hides_applied_and_discarded_unless_all(tmp_path: Path) -> None:
    statuses = {
        "fp-High": "applied",
        "fp-Mid": "interview",
        "fp-Low": "discarded",
    }
    default = render(_sample_result(), tmp_path / "a.html", statuses=statuses).read_text(
        encoding="utf-8"
    )
    shown = render(
        _sample_result(), tmp_path / "b.html", statuses=statuses, show_all=True
    ).read_text(encoding="utf-8")

    assert "Summary for High" not in default
    assert "Summary for Low" not in default
    assert "Summary for Mid" in default
    assert "Summary for High" in shown
    assert "Summary for Low" in shown


def test_ineligible_list_shows_status_badge(tmp_path: Path) -> None:
    result = _sample_result()
    match = _match("Abroad", 90)
    match.result.remote_eligible = "no"
    result.matches.append(match)

    html = render(
        result, tmp_path / "r.html", statuses={"fp-Abroad": "applied"}, show_all=True
    ).read_text(encoding="utf-8")

    ineligible = html.split('id="ineligible-heading"')[1].split("</section>")[0]
    assert '<span class="badge badge-warn">applied</span>' in ineligible


def test_report_hides_marked_offers_from_discards_unless_all(tmp_path: Path) -> None:
    result = _sample_result()
    statuses = {"fp-a": "applied", "fp-b": "interview"}
    default = render(result, tmp_path / "a.html", statuses=statuses).read_text(encoding="utf-8")
    shown = render(result, tmp_path / "b.html", statuses=statuses, show_all=True).read_text(
        encoding="utf-8"
    )

    assert "<li>fp-a</li>" not in default
    assert "<li>fp-b</li>" in default
    assert "<li>fp-a</li>" in shown


def test_report_shows_job_id_in_ineligible_list(tmp_path: Path) -> None:
    result = _sample_result()
    match = _match("Abroad", 90)
    match.result.remote_eligible = "no"
    match.job.fingerprint = "fedcba9876543210"
    result.matches.append(match)
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")
    assert '<code class="job-id">fedcba98</code>' in html


def test_card_shows_offer_language(tmp_path: Path) -> None:
    match = _match("Good", 90)
    match.job.lang = "pt"
    result = RunResult(run_id=5, started_at="2026-10-01", matches=[match])
    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "· pt</span>" in html


def test_applications_and_salary_render_as_chips(tmp_path: Path) -> None:
    match = _match("Crowded", 90)
    match.job.applications_count = 630
    match.job.salary_min, match.job.salary_max = 1500, 2500
    match.job.salary_currency, match.job.salary_period = "USD", "month"
    plain = _match("Plain", 80)
    result = RunResult(run_id=4, started_at="2026-10-01", matches=[match, plain])

    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert html.count("630 applicants") == 1
    assert html.count("USD 1500-2500 / month") == 1
    assert html.count("applicants") == 1


def test_salary_chip_omits_missing_currency_and_period(tmp_path: Path) -> None:
    match = _match("Bare", 90)
    match.job.salary_min, match.job.salary_max = 1500, 2500
    result = RunResult(run_id=5, started_at="2026-10-01", matches=[match])

    html = render(result, tmp_path / "r.html").read_text(encoding="utf-8")

    assert '<span class="chip">1500-2500</span>' in html
    assert "None 1500" not in html
    assert "2500 / None" not in html


def test_older_match_renders_and_only_current_one_is_marked_new(tmp_path: Path) -> None:
    result = RunResult(
        run_id=9,
        started_at="2026-10-01",
        matches=[_match("Older", 90), _match("Current", 80)],
    )

    html = render(result, tmp_path / "r.html", new={"fp-Current"}).read_text(encoding="utf-8")

    older, current = html.split('class="card"')[1:3]
    assert "Older" in older and ">nuevo<" not in older
    assert "Current" in current and ">nuevo<" in current


def test_report_labels_post_date_and_falls_back_to_first_seen(tmp_path: Path) -> None:
    from datetime import date

    dated = _match("Dated", 85)
    dated.job.posted_at = "2026-12-04T17:09:57-05:00"
    undated = _match("Undated", 80)
    undated.job.first_seen = "2026-12-08T10:00:00+00:00"
    result = RunResult(run_id=1, started_at="2026-12-09", matches=[dated, undated])

    html = render(result, tmp_path / "r.html", today=date(2026, 12, 9)).read_text()

    assert "Publicada 2026-12-04 · hace 5 días" in html
    assert "T17:09:57" not in html
    assert "Sin fecha de publicación · vista por primera vez 2026-12-08" in html


def test_report_shows_contact_emails_from_the_description(tmp_path: Path) -> None:
    match = _match("Mail", 85)
    match.job.description = (
        "Write to Talent@TryJeeves.com or talent@tryjeeves.com. "
        "Accommodations: candidate_accessibility@elastic.co, noreply@acme.com. "
        "Follow youtube.com/@acme and allow emails from @acme.com."
    )
    result = RunResult(run_id=1, started_at="2026-12-09", matches=[match])

    html = render(result, tmp_path / "r.html").read_text()

    assert 'href="mailto:talent@tryjeeves.com"' in html
    assert html.count("mailto:") == 1


def test_cards_are_collapsed_with_a_scannable_summary(tmp_path: Path) -> None:
    html = render(_sample_result(), tmp_path / "r.html").read_text()

    card = html.split('<details class="card">')[1]
    head, body = card.split("</summary>", 1)
    assert "85" in head and "High" in head and "Summary for High" in head
    assert "Stack" in body
    assert "toggleCards(true)" in html


def test_offer_links_open_in_a_new_tab(tmp_path: Path) -> None:
    html = render(_sample_result(), tmp_path / "r.html").read_text()

    assert '<a href="https://example.com/high" target="_blank" rel="noopener noreferrer">' in html
