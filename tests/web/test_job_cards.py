import re
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest
from jinja2 import TemplateRuntimeError
from pydantic import ValidationError

from applywell.schemas.jobs import JobPosting
from applywell.web.job_cards import (
    COMPANY_COLOURS,
    JobCard,
    JobList,
    PublishedDay,
    company_colour,
    company_initial,
)
from applywell.web.job_samples import MANY_PLACES, job_card_samples, job_list_samples, said
from applywell.web.reason import Reason
from applywell.web.templating import environment
from tests.web.markup import assert_ids_are_distinct, element, elements

SAMPLES = job_card_samples("test")
LISTS = job_list_samples("test")
BOTH = SAMPLES["both"]
CARD_ID = UUID("0198f0a0-0000-7000-8000-000000000001")
NOW = datetime(2026, 12, 25, 1, tzinfo=timezone(timedelta(hours=5, minutes=30)))
WEST = datetime(2026, 12, 24, 22, tzinfo=timezone(timedelta(hours=-8)))
TAG = re.compile(r"<[^>]+>")


def changed(**changes: object) -> JobCard:
    return JobCard.model_validate(BOTH.model_dump() | changes)


def render(call: str, **values: object) -> str:
    source = '{% import "macros/jobs.html" as jobs %}{{ jobs.' + call + " }}"
    return environment.from_string(source).render(token="token", **values)


def card(job: JobCard, options: str = "") -> str:
    return render(f"job_card(job, token{options})", job=job)


def words(page: str) -> str:
    return " ".join(TAG.sub(" ", page).split())


@pytest.mark.parametrize(
    ("published", "day", "age", "date_words"),
    [
        (NOW, "2026-12-25", "today", "25 December"),
        (datetime(2026, 12, 24, 19, tzinfo=UTC), "2026-12-25", "today", "25 December"),
        (datetime(2026, 12, 24, 18, tzinfo=UTC), "2026-12-24", "yesterday", "24 December"),
        (NOW - timedelta(days=13), "2026-12-12", "13 days ago", "12 December"),
        (NOW - timedelta(days=14), "2026-12-11", "2 weeks ago", "11 December"),
        (NOW - timedelta(days=59), "2026-10-27", "8 weeks ago", "27 October"),
        (NOW - timedelta(days=60), "2026-10-26", "2 months ago", "26 October"),
        (NOW - timedelta(days=729), "2024-12-26", "24 months ago", "26 December 2024"),
        (NOW - timedelta(days=730), "2024-12-25", "2 years ago", "25 December 2024"),
        (NOW + timedelta(days=30), "2027-01-24", None, "24 January 2027"),
        (datetime.max.replace(tzinfo=UTC), "9999-12-31", None, "31 December 9999"),
    ],
)
def test_a_date_is_given_in_words_and_exactly(
    published: datetime, day: str, age: str | None, date_words: str
) -> None:
    shown = PublishedDay.seen_from(NOW, published)

    assert (shown.day.isoformat(), shown.age_words, shown.date_words) == (day, age, date_words)


@pytest.mark.parametrize(
    ("now", "ahead", "day", "age"),
    [
        (NOW, timedelta(minutes=1), "2026-12-25", "today"),
        (NOW, timedelta(minutes=30), "2026-12-25", "today"),
        (NOW, timedelta(hours=23), "2026-12-26", None),
        (WEST, timedelta(minutes=10), "2026-12-24", "today"),
        (WEST, timedelta(hours=2), "2026-12-25", None),
    ],
)
def test_a_moment_just_ahead_falls_on_the_day_of_the_person(
    now: datetime, ahead: timedelta, day: str, age: str | None
) -> None:
    shown = PublishedDay.seen_from(now, (now + ahead).astimezone(UTC))

    assert (shown.day.isoformat(), shown.age_words) == (day, age)


def test_the_card_shows_the_age_and_a_date_a_machine_can_read() -> None:
    assert "Published 3 days ago, 22 December" in words(card(BOTH))
    assert '<time datetime="2026-12-22">22 December</time>' in card(BOTH)

    ahead = PublishedDay.seen_from(NOW, NOW + timedelta(days=30))
    assert "Published on 24 January 2027" in words(card(changed(published=ahead)))
    assert "Published" not in card(changed(published=None))


def test_text_from_outside_loses_what_turns_or_hides_it() -> None:
    job = changed(
        title="\u202eEngineer\u2066\n II ",
        company="\u200b\u202e ",
        places=(" Berlin", "Berlin\u200f", "\u2069", "Pune"),
        reasons_for=said("\u202ePython\n "),
    )

    assert (job.title, job.company) == ("Engineer II", None)
    assert (job.places, job.reasons_for) == (("Berlin", "Pune"), said("Python"))


@pytest.mark.parametrize("unseen", ["\u200b", "\ufeff", "\u00ad", "\u2060"])
def test_a_place_with_an_unseen_character_is_the_same_place(unseen: str) -> None:
    assert changed(places=("Berlin", f"Ber{unseen}lin")).places == ("Berlin",)


def test_joiners_that_some_scripts_need_are_kept() -> None:
    assert changed(title="क्\u200dष").title == "क्\u200dष"


@pytest.mark.parametrize("title", ["\u202e", "\u3164", "\uffa0 \uffa0", "\u2800", "\u200d"])
def test_a_title_that_shows_nothing_is_named_in_words(title: str) -> None:
    job = changed(title=title)

    assert job.spoken_name == "Job without a title at Marrow & Pine"
    assert "Job without a title" in card(job)


def test_markup_from_outside_is_shown_as_text() -> None:
    page = card(SAMPLES["hostile"])

    assert {item.tag for item in elements(page)}.isdisjoint({"b", "i", "script"})
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&amp;lt;Python&amp;gt;" in page


@pytest.mark.parametrize("url", ["http://jobs.example.com/1", "javascript:alert(1)", "/jobs/1"])
def test_only_a_secure_address_can_be_opened(url: str) -> None:
    with pytest.raises(ValidationError):
        changed(url=url)


@pytest.mark.parametrize("path", ["https://example.com", "//example.com", "/\\example.com", "jobs"])
def test_a_choice_is_sent_only_to_the_app(path: str) -> None:
    with pytest.raises(ValidationError):
        changed(decision_path=path)


def test_the_title_opens_the_employers_page_safely_and_says_so() -> None:
    [link] = [item for item in elements(card(BOTH)) if item.tag == "a"]

    assert link.attributes["href"] == str(BOTH.url)
    assert link.attributes["target"] == "_blank"
    assert link.attributes["rel"] == "noopener noreferrer"
    assert "page in a new tab)" in words(card(BOTH))


def test_a_closed_job_has_nothing_to_press() -> None:
    page = card(SAMPLES["closed"])

    assert "No longer open" in words(page)
    assert {item.tag for item in elements(page)}.isdisjoint({"a", "button", "form"})


def test_a_job_that_was_applied_to_has_nothing_to_choose() -> None:
    page = card(SAMPLES["applied"])

    assert "Your application is on its way or sent" in words(page)
    assert {item.tag for item in elements(page)}.isdisjoint({"button", "form"})


def test_the_place_is_told_in_as_few_words_as_possible() -> None:
    assert "Remote Berlin Published" in words(card(BOTH))
    assert "Berlin or Pune Published" in words(card(changed(places=("Berlin", "Pune"))))
    assert "Some days in the office Place not given" in words(
        card(changed(places=(), workplace="hybrid"))
    )
    assert "Place not given" in words(card(changed(places=(), workplace=None)))
    assert "Place not given" not in card(changed(places=(), workplace="remote"))


def test_every_place_of_many_can_be_reached() -> None:
    page = card(SAMPLES["many_places"])

    assert "Berlin and 12 more places" in words(page)
    assert [name for name in MANY_PLACES if page.count(f"<bdi>{name}</bdi>") != 1] == []


@pytest.mark.parametrize(("count", "more"), [(4, None), (5, 2), (30, 27)])
def test_no_reason_is_lost_when_there_are_many(count: int, more: int | None) -> None:
    reasons = tuple(f"Reason {number}." for number in range(count))
    page = card(changed(reasons_for=(), reasons_against=said(*reasons)))

    assert [reason for reason in reasons if reason not in page] == []
    assert ("more reasons" in page) is (more is not None)
    if more:
        assert f"{more} more reasons it may not fit" in page


def test_a_job_without_reasons_has_no_empty_place_for_them() -> None:
    page = card(changed(reasons_for=(), reasons_against=()))

    assert "Why it" not in page
    assert "job__reasons" not in page


def test_a_reason_shows_the_words_of_the_post_it_rests_on() -> None:
    quoted = Reason(words="Asks for 5 years", quote="5+ years\u202e of <b>care</b>")
    page = card(changed(reasons_for=(), reasons_against=(quoted,)))

    assert "“<bdi>5+ years of &lt;b&gt;care&lt;/b&gt;</bdi>”" in page
    assert "blockquote" not in card(changed(reasons_for=(), reasons_against=said("One")))


def test_each_kind_of_reason_has_its_own_sign_and_keeps_its_direction_to_itself() -> None:
    fits = card(changed(reasons_for=said("One", "Two"), reasons_against=()))
    misfits = card(changed(reasons_for=(), reasons_against=said("One", "Two")))

    assert (fits.count("lucide-check"), fits.count("lucide-minus")) == (2, 0)
    assert (misfits.count("lucide-check"), misfits.count("lucide-minus")) == (0, 2)
    for page in (fits, misfits):
        assert page.count('class="reason__text"><bdi>') == 2


@pytest.mark.parametrize("state", ["undecided", "will_apply", "skipped"])
def test_a_card_has_its_own_place_for_a_failure(state: str) -> None:
    page = card(changed(state=state))
    place = f"job-{BOTH.id}-notices"

    [form] = [item for item in elements(page) if item.tag == "form"]
    assert form.attributes["data-notices"] == place
    assert element(page, place).attributes["role"] == "alert"


def test_no_card_shows_a_score() -> None:
    for sample in SAMPLES.values():
        assert "%" not in card(sample)


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (', saving="undo"', "cannot be saving: undo"),
        (', saving="later"', "cannot be saving: later"),
    ],
)
def test_a_card_in_a_state_that_cannot_be_is_refused(call: str, message: str) -> None:
    with pytest.raises(TemplateRuntimeError, match=message):
        card(BOTH, call)


def test_a_card_that_sends_a_choice_needs_its_token() -> None:
    with pytest.raises(TemplateRuntimeError, match="needs its token"):
        render('job_card(job, "")', job=BOTH)


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ('badge(" ")', "badge needs words"),
        ('disclosure("")', "needs? words"),
        ('external_link("", "https://example.com", "opens elsewhere")', "needs words"),
        ('external_link("Job", "https://example.com", "")', "leaves the app says so"),
        ('button("Skip", type="button", about=" ")', "is about needs words"),
    ],
)
def test_shared_parts_refuse_to_be_without_words(call: str, message: str) -> None:
    with pytest.raises(TemplateRuntimeError, match=message):
        environment.from_string('{% import "macros/ui.html" as ui %}{{ ui.' + call + " }}").render()


@pytest.mark.parametrize(
    ("shown", "total", "older_path", "newest_path"),
    [
        (1, 0, None, None),
        (1, 2, None, None),
        (0, 5, None, None),
        (1, 1, "/jobs?cursor=a", None),
        (0, 5, "/jobs?cursor=a", "/jobs"),
    ],
)
def test_a_list_that_hides_or_invents_jobs_is_refused(
    shown: int, total: int, older_path: str | None, newest_path: str | None
) -> None:
    with pytest.raises(ValidationError):
        JobList(jobs=(BOTH,) * shown, total=total, older_path=older_path, newest_path=newest_path)


@pytest.mark.parametrize(
    ("name", "said", "unsaid"),
    [
        (
            "list",
            ["48 jobs for you", "This page shows the newest 3 of 48.", "Show older jobs"],
            ["Back to the newest jobs", "older jobs."],
        ),
        ("one", ["1 job for you"], ["Show older", "This page shows", "Back to the newest"]),
        (
            "middle",
            ["These are older jobs.", "This page shows 1 older job of 48.", "Show older jobs"],
            ["the newest 1"],
        ),
        ("last", ["This page shows 1 older job of 48.", "Back to the newest jobs"], ["Show older"]),
        (
            "emptied",
            ["25 jobs for you", "No older jobs are left to decide on.", "Back to the newest jobs"],
            ["This page shows", "A title opens", "Show older"],
        ),
    ],
)
def test_each_page_of_the_list_says_only_what_is_so(
    name: str, said: list[str], unsaid: list[str]
) -> None:
    page = words(render("job_list(list, token)", list=LISTS[name]))

    assert [text for text in said if text not in page] == []
    assert [text for text in unsaid if text in page] == []


def test_the_list_leads_to_older_jobs_by_a_link() -> None:
    page = render("job_list(list, token)", list=LISTS["list"])

    assert 'href="/gallery?page=older"' in page
    assert_ids_are_distinct(page)


def test_an_empty_list_says_what_happens_next() -> None:
    page = words(render("job_list(list, token)", list=LISTS["none"]))

    assert "No jobs are waiting for your choice" in page
    assert "Look again later." in page
    assert "by themselves yet" in page


def test_an_unclear_place_is_said_while_the_job_is_open() -> None:
    assert "Check the place:" in card(SAMPLES["place_unclear"])
    assert "Check the place:" not in card(BOTH)
    assert "Check the place:" not in card(changed(place_unclear=True, state="closed"))


@pytest.mark.parametrize(
    ("company", "initial"), [("marrow", "M"), ("«Éclair»", "É"), ("3D Labs", "3"), ("ßen", "S")]
)
def test_a_company_is_marked_with_its_first_letter(company: str, initial: str) -> None:
    assert company_initial(company) == initial
    assert company_colour(company) == company_colour(company.upper()) in COMPANY_COLOURS


def test_a_company_without_letters_gets_a_sign_instead() -> None:
    assert company_initial("***") is None
    assert "lucide-building-2" in card(changed(company="***"))


def test_a_card_can_be_filled_from_any_posting_a_feed_can_hold() -> None:
    posting = JobPosting(
        platform="ashby",
        board="example",
        external_id="1",
        company=None,
        title="x" * 1000,
        locations=tuple(f"Place {number}" for number in range(500)),
        workplace=None,
        description="",
        url=BOTH.url,
        published_at=None,
        updated_at=None,
    )
    job = changed(
        id=CARD_ID,
        title=posting.title,
        company=posting.company,
        places=posting.locations,
        workplace=posting.workplace,
        url=posting.url,
        published=None,
    )

    assert "Place 0 and 499 more places" in words(card(job))
