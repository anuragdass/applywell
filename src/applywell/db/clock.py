from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, DateTime, func


def from_now(seconds: float) -> ColumnElement[datetime]:
    return func.clock_timestamp(type_=DateTime(timezone=True)) + timedelta(seconds=seconds)


def lease_until(seconds: float) -> ColumnElement[datetime]:
    """The very same time wherever it is written in one transaction."""
    return func.now(type_=DateTime(timezone=True)) + timedelta(seconds=seconds)
