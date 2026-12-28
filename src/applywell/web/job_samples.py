from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Final
from uuid import NAMESPACE_URL, uuid5

from applywell.web.days import ShownDay
from applywell.web.job_cards import JobCard, JobList
from applywell.web.reason import Reason, ReasonLink

NOW: Final = datetime(2026, 12, 25, 12, tzinfo=UTC)
FITS: Final = (
    "The title fits a role you prefer: Backend Engineer",
    "Names 3 of your skills: Kafka, Postgres and Python",
)
MISFITS: Final = ("Asks for Kafka, which is not on your resume",)
YEARS_SHORT: Final = Reason(
    words="Asks for 5 years of experience, and the jobs in your profile add up to "
    "4 years and 2 months",
    quote="You bring 5+ years of building and running services",
)
MANY_PLACES: Final = (
    "Berlin",
    "Hamburg",
    "Munich",
    "Cologne",
    "Frankfurt am Main",
    "Stuttgart",
    "Leipzig",
    "Vienna",
    "Zurich",
    "Amsterdam",
    "Copenhagen",
    "Llanfairpwllgwyngyllgogerychwyrndrobwllllantysiliogogogoch",
    "Warsaw",
)


def said(*words: str) -> tuple[Reason, ...]:
    return tuple(Reason(words=reason) for reason in words)


def _job(theme: str, name: str, **changes: object) -> JobCard:
    return JobCard.model_validate(
        {
            "id": uuid5(NAMESPACE_URL, f"{theme}/{name}"),
            "title": "Backend Engineer, Payments",
            "company": "Marrow & Pine",
            "places": ("Berlin",),
            "place_unclear": False,
            "workplace": "remote",
            "published": ShownDay.seen_from(NOW, NOW - timedelta(days=3)),
            "url": "https://jobs.example.com/backend-engineer",
            "reasons_for": said(*FITS),
            "reasons_against": (YEARS_SHORT,),
            "state": "undecided",
            "decision_path": "/gallery",
        }
        | changes
    )


def job_list_samples(theme: str) -> dict[str, JobList]:
    job = partial(_job, theme)
    listed = (
        job("list-1"),
        job(
            "list-2",
            title="Staff Software Engineer",
            company="Osprey Health",
            places=("New York",),
            workplace="hybrid",
            published=ShownDay.seen_from(NOW, NOW - timedelta(days=1)),
            reasons_for=said(
                "Designing interfaces at scale matches your last role",
            ),
            reasons_against=said(
                "In the office 3 days a week",
            ),
        ),
        job(
            "list-3",
            title="Python Engineer, Data Platform",
            company="Tidewell",
            places=("Hyderabad", "Pune"),
            workplace=None,
            published=ShownDay.seen_from(NOW, NOW - timedelta(days=20)),
            reasons_for=said("Airflow and Python match", "Accepts a 60-day notice period"),
            reasons_against=(),
        ),
    )
    return {
        "list": JobList(jobs=listed, total=48, older_path="/gallery?page=older"),
        "one": JobList(jobs=(job("one"),), total=1),
        "none": JobList(jobs=(), total=0),
        "middle": JobList(
            jobs=(job("middle"),), total=48, older_path="/gallery?page=last", newest_path="/gallery"
        ),
        "last": JobList(jobs=(job("last"),), total=48, newest_path="/gallery"),
        "emptied": JobList(jobs=(), total=25, newest_path="/gallery"),
    }


def job_card_samples(theme: str) -> dict[str, JobCard]:
    job = partial(_job, theme)
    return {
        "both": job("both"),
        "saving_apply": job("saving_apply"),
        "saving_skip": job("saving_skip"),
        "for": job("for", company="Kestrel Labs", reasons_against=()),
        "against": job(
            "against",
            company="Larkfield",
            workplace="onsite",
            reasons_for=(),
            reasons_against=said(
                "In the office every day, and you prefer remote",
            ),
        ),
        "requirements": job(
            "requirements",
            company="Sorrel Freight",
            reasons_for=said("Your profile shows 6 of the 8 things it requires"),
            reasons_against=(
                Reason(
                    words="Requires Kubernetes, which is not in your profile",
                    quote="You have run services on Kubernetes",
                    link=ReasonLink(words="Add Kubernetes if you have it", path="/gallery"),
                ),
                Reason(
                    words="Requires “on-call rotation”. Check this one yourself",
                    quote="You will join the on-call rotation",
                ),
            ),
        ),
        "unmatched": job("unmatched", company="Quillon", reasons_for=(), reasons_against=()),
        "place_unclear": job(
            "place_unclear",
            places=("Home office, flexible",),
            place_unclear=True,
            reasons_for=(),
            reasons_against=(),
        ),
        "will_apply": job("will_apply", state="will_apply"),
        "skipped": job("skipped", state="skipped"),
        "saving_undo": job("saving_undo", state="skipped"),
        "closed": job("closed", state="closed"),
        "applied": job("applied", state="applied"),
        "no_company": job("no_company", company=None),
        "many_places": job("many_places", company="Brambleworks", places=MANY_PLACES),
        "no_place": job("no_place", company="Tidewell", places=(), workplace=None),
        "remote": job("remote", company="Halden Systems", places=()),
        "undated": job("undated", company="Osprey Health", published=None),
        "long": job(
            "long",
            title="Senior Staff Software Engineer, Distributed Payments Infrastructure and "
            "Donaudampfschifffahrtsgesellschaftskapitänsausbildung (all genders)",
            company="Rechtsschutzversicherungsgesellschaften and Partners International Holding",
            places=("Frankfurt am Main, Hesse, Germany, or anywhere in the European Union",),
            workplace="hybrid",
            published=ShownDay.seen_from(NOW, NOW - timedelta(days=400)),
            reasons_for=said(
                "You led the move of a payments system from one database to several without "
                "stopping it, which is the first thing this employer asks for",
            ),
            reasons_against=said(
                "Asks for a Rechtsschutzversicherungsgesellschaftenzertifikat, "
                "which is not on your resume",
            ),
        ),
        "many_reasons": job(
            "many_reasons",
            reasons_for=said(
                *FITS,
                "Pays more than your minimum",
                "Accepts a 60-day notice period",
                "A team of eight, close to the size of your last one",
                "Reading and writing English every day",
            ),
            reasons_against=said(
                *MISFITS,
                "On call one week in six",
                "Asks for 8 years, and you have 5",
                "Travel to Berlin four times a year",
                "The team works in German on Fridays",
            ),
        ),
        "hostile": job(
            "hostile",
            title="<b>Engineer</b> \u202egnireenignE\u2066 <script>alert(1)</script>",
            company="مهندسون معًا",
            places=("تل أبيب", "Berlin\n\n\tMitte"),
            reasons_for=said(
                "&lt;Python&gt; & <i>Postgres</i>",
            ),
            reasons_against=said(
                "\u202ddeificeps toN",
            ),
        ),
    }
