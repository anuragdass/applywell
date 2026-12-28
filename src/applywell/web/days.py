"""The day of a moment as the person sees it, and how long ago it was."""

from datetime import date, datetime
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, Field

DAYS_IN_A_WEEK: Final = 7
DAYS_IN_A_MONTH: Final = 30
DAYS_IN_A_YEAR: Final = 365


class ShownDay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date
    date_words: str = Field(min_length=1)
    age_words: str | None

    @classmethod
    def seen_from(cls, now: datetime, moment: datetime) -> Self:
        day = _day_seen_from(now, moment)
        age = (now.date() - day).days
        return cls(
            day=day,
            date_words=_date_in_words(day, now.year),
            age_words=_age_in_words(age) if age >= 0 else None,
        )


def _day_seen_from(now: datetime, moment: datetime) -> date:
    try:
        return moment.astimezone(now.tzinfo).date()
    except OverflowError:
        # The last day Python knows has no next day in a zone further east.
        return moment.date()


def _date_in_words(day: date, this_year: int) -> str:
    words = f"{day.day} {day:%B}"
    return words if day.year == this_year else f"{words} {day.year}"


def _age_in_words(days: int) -> str:
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 2 * DAYS_IN_A_WEEK:
        return f"{days} days ago"
    if days < 2 * DAYS_IN_A_MONTH:
        return f"{days // DAYS_IN_A_WEEK} weeks ago"
    if days < 2 * DAYS_IN_A_YEAR:
        return f"{days // DAYS_IN_A_MONTH} months ago"
    return f"{days // DAYS_IN_A_YEAR} years ago"
