"""What the page of the watched companies says."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from uuid import UUID

from applywell.clients.job_feed import BoardNameInvalidError
from applywell.schemas.added_companies import AddedCompany
from applywell.schemas.jobs import FeedFailure
from applywell.services.added_companies import ADDED_COMPANIES_MAX
from applywell.services.job_board_links import (
    JobBoardLinkError,
    NoCompanyInLinkError,
    NotALinkError,
    UnsupportedSiteError,
)
from applywell.web.job_paths import COMPANIES_PATH

NAME_THE_COMPANY: Final = "Enter the name of the company."
NAME_TOO_LONG: Final = "Use 100 characters at most for the name."
PASTE_A_LINK: Final = "Paste the link to the company's list of jobs."
TOO_MANY: Final = (
    f"You can add {ADDED_COMPANIES_MAX} companies at most. Remove one before you add another."
)
_NO_COMPANY: Final = "This link does not say which company it belongs to. Open its list of jobs."
_LINK_PROBLEMS: Final[Mapping[type[Exception], str]] = {
    NotALinkError: "This is not a link. Copy the whole address from your browser.",
    UnsupportedSiteError: (
        "Jobs can be read only from Greenhouse, Ashby, Lever and Workday. "
        "Open one of the company's jobs: its address has to hold "
        "greenhouse.io, ashbyhq.com, lever.co or myworkdayjobs.com."
    ),
    NoCompanyInLinkError: _NO_COMPANY,
    BoardNameInvalidError: _NO_COMPANY,
}
_FAILURES: Final[Mapping[FeedFailure, str]] = {
    "board_name_invalid": "There is no list of jobs at this link. Remove it and check the link.",
    "board_not_found": "There is no list of jobs at this link. Remove it and check the link.",
    "board_refused": (
        "The company's page asks for a security check, which only a person can pass. It is tried "
        "again in a few hours. Until then, look at its jobs on its own page."
    ),
    "board_unavailable": "The company's page did not answer. It is tried again soon.",
    "read_interrupted": "Reading its jobs was interrupted. It is tried again in a few hours.",
    "read_timed_out": "Reading its jobs took too long. It is tried again in a few hours.",
    "response_invalid": "Its list of jobs could not be read. It is tried again in a few hours.",
    "job_id_invalid": "Its list of jobs could not be read. It is tried again in a few hours.",
    "job_not_found": "Its list of jobs could not be read. It is tried again in a few hours.",
}


class CompanySaid(StrEnum):
    ADDED = "added"
    ALREADY_ADDED = "already_added"
    ALREADY_WATCHED = "already_watched"
    REMOVED = "removed"
    WATCHED_FOR_OTHERS = "watched_for_others"
    GONE = "gone"


SAID: Final[Mapping[CompanySaid, str]] = {
    CompanySaid.ADDED: "The company is added. Its jobs are read within a few minutes.",
    CompanySaid.ALREADY_ADDED: "You already added this company.",
    CompanySaid.ALREADY_WATCHED: "The jobs of this company are already read. See the list below.",
    CompanySaid.REMOVED: "The company is removed, and its jobs have left your list.",
    CompanySaid.WATCHED_FOR_OTHERS: (
        "The company is removed from your list. Its jobs can still appear, because someone else "
        "here wants them too. To leave them out, name it among the companies to avoid."
    ),
    CompanySaid.GONE: "That company was already removed.",
}


@dataclass(frozen=True)
class CompanyCard:
    element_id: str
    name: str
    status: str
    is_problem: bool
    remove_path: str


def link_problem(error: JobBoardLinkError | BoardNameInvalidError) -> str:
    return _LINK_PROBLEMS[type(error)]


def company_card(company: AddedCompany) -> CompanyCard:
    return CompanyCard(
        element_id=f"company-{company.board_id}",
        name=company.company,
        status=_status(company),
        is_problem=company.last_failure is not None,
        remove_path=remove_path(company.board_id),
    )


def remove_path(board_id: UUID) -> str:
    return f"{COMPANIES_PATH}/{board_id}/remove"


def _status(company: AddedCompany) -> str:
    if company.last_failure:
        problem = _FAILURES[company.last_failure]
        return f"{_jobs(company)} {problem}" if company.last_succeeded_at else problem
    if company.last_checked_at is None:
        return "Its jobs are being read. This takes a few minutes at most."
    return _jobs(company)


def _jobs(company: AddedCompany) -> str:
    if not company.open_jobs:
        return "No open jobs right now."
    counted = "1 open job" if company.open_jobs == 1 else f"{company.open_jobs:,} open jobs"
    if company.in_countries == company.open_jobs:
        return f"{counted}, {'in' if company.open_jobs == 1 else 'all in'} your countries."
    inside = f"{company.in_countries:,}" if company.in_countries else "none"
    return f"{counted}, {inside} in your countries."
