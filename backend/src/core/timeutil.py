"""Границы суток в часовом поясе объекта (а не в UTC)."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from src.config import settings


def day_start(day: date) -> datetime:
    """Начало календарного дня объекта, выраженное в UTC."""
    local = datetime.combine(day, time.min, tzinfo=ZoneInfo(settings.app_timezone))
    return local.astimezone(timezone.utc)


def next_day_start(day: date) -> datetime:
    """Начало следующего дня — исключающая верхняя граница фильтра «по дату»."""
    return day_start(day + timedelta(days=1))


def today_start() -> datetime:
    return day_start(datetime.now(ZoneInfo(settings.app_timezone)).date())
