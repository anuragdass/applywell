"""Says on an open list of jobs what it would show besides."""

from typing import Final

from pydantic import AwareDatetime, BaseModel, Field

from applywell.schemas.open_jobs import (
    JobView,
    ListMoment,
    ListNews,
    NewsView,
    OpenJobsPage,
    SkillSearchState,
)

LOOKED_UP: Final = "The jobs that fit your skills have been looked up."
NOT_FINISHED: Final = (
    "The search by your skills did not finish. "
    "It is tried again when your skills or the open jobs change."
)


PROFILE_CHANGED: Final = "Your profile has changed since this list was shown."


class ShownList(BaseModel):
    """What the page knows of the list it shows, sent back with each question for news."""

    view: NewsView
    page: JobView = "matching"
    """The list itself, of which news is told as that of another one."""
    profile_version: str
    read_at: AwareDatetime
    matched_at: AwareDatetime | None = None
    search: SkillSearchState
    told: str = Field(default="", max_length=200)

    @property
    def moment(self) -> ListMoment:
        return ListMoment(read_at=self.read_at, matched_at=self.matched_at)


def shown_list(page: OpenJobsPage) -> ShownList:
    return ShownList(
        view="all" if page.view == "all" else "matching",
        page=page.view,
        profile_version=page.profile_version,
        read_at=page.moment.read_at,
        matched_at=page.moment.matched_at,
        search=page.skill_search,
    )


def news_sentence(news: ListNews, shown: ShownList) -> str | None:
    if news.profile_version != shown.profile_version:
        return PROFILE_CHANGED
    if shown.search == "looking_up" and news.skill_search == "up_to_date":
        return LOOKED_UP
    if news.new_jobs:
        return _new_jobs(news.new_jobs, shown.view)
    if news.skill_search == "failed" and shown.search != "failed":
        return NOT_FINISHED
    return None


def _new_jobs(count: int, view: NewsView) -> str:
    counted = "1 new job" if count == 1 else f"{count:,} new jobs"
    if view == "all":
        return f"{counted} in your countries."
    return f"{counted} {'fits' if count == 1 else 'fit'} you."
