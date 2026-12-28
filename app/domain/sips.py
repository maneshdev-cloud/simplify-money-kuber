"""Pure SIP scheduling, month-end rollover, and lifecycle transition rules."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

VALID_FREQUENCIES = frozenset({"daily", "weekly", "monthly"})
MAX_INSTALMENTS_CAP = 366


class InvalidSipScheduleError(ValueError):
    """Raised when SIP frequency, start_date, day_of_month, or end bounds are invalid."""


@dataclass(frozen=True)
class InitialSipSchedule:
    frequency: str
    start_date: date
    anchor_day_of_month: int | None
    next_due_date: date
    is_past_start_catchup: bool


def clamp_day_of_month(year: int, month: int, anchor_day: int) -> date:
    """Clamp anchor day (e.g., 31) to the last valid calendar day of (year, month)."""
    if anchor_day < 1 or anchor_day > 31:
        raise InvalidSipScheduleError("day_of_month must be between 1 and 31.")
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(anchor_day, last_day))


def _next_year_month(year: int, month: int) -> tuple[int, int]:
    if month == 12:
        return year + 1, 1
    return year, month + 1


def advance_due_date(
    current_due: date,
    *,
    frequency: str,
    anchor_day: int | None,
) -> date:
    """Compute the next SIP due date without drifting month-end anchors."""
    if frequency not in VALID_FREQUENCIES:
        raise InvalidSipScheduleError(
            f"Unsupported SIP frequency '{frequency}'. Use daily, weekly, or monthly."
        )
    if frequency == "daily":
        return current_due + timedelta(days=1)
    if frequency == "weekly":
        return current_due + timedelta(days=7)

    target_day = anchor_day if anchor_day is not None else current_due.day
    next_year, next_month = _next_year_month(current_due.year, current_due.month)
    return clamp_day_of_month(next_year, next_month, target_day)


def compute_initial_schedule(
    *,
    frequency: str,
    start_date: date,
    today: date,
    day_of_month: int | None = None,
    end_date: date | None = None,
    instalment_count: int | None = None,
    max_past_days: int = 365,
) -> InitialSipSchedule:
    """Validate SIP schedule inputs and determine initial anchor_day and next_due_date."""
    clean_freq = frequency.strip().lower()
    if clean_freq not in VALID_FREQUENCIES:
        raise InvalidSipScheduleError(
            f"Unsupported SIP frequency '{frequency}'. Use daily, weekly, or monthly."
        )

    if (today - start_date).days > max_past_days:
        raise InvalidSipScheduleError(
            f"start_date cannot be more than {max_past_days} days in the past."
        )

    if instalment_count is not None and (
        instalment_count <= 0 or instalment_count > MAX_INSTALMENTS_CAP
    ):
        raise InvalidSipScheduleError(
            f"instalment_count must be between 1 and {MAX_INSTALMENTS_CAP}."
        )

    anchor: int | None = None
    if clean_freq == "monthly":
        anchor = day_of_month if day_of_month is not None else start_date.day
        if anchor < 1 or anchor > 31:
            raise InvalidSipScheduleError("day_of_month must be between 1 and 31.")
        candidate = clamp_day_of_month(start_date.year, start_date.month, anchor)
        if candidate < start_date:
            ny, nm = _next_year_month(start_date.year, start_date.month)
            next_due = clamp_day_of_month(ny, nm, anchor)
        else:
            next_due = candidate
    else:
        if day_of_month is not None:
            raise InvalidSipScheduleError(
                "day_of_month is only valid for monthly SIP schedules."
            )
        next_due = start_date

    if end_date is not None and end_date < next_due:
        raise InvalidSipScheduleError(
            "end_date must be on or after the first scheduled instalment date."
        )

    return InitialSipSchedule(
        frequency=clean_freq,
        start_date=start_date,
        anchor_day_of_month=anchor,
        next_due_date=next_due,
        is_past_start_catchup=next_due < today,
    )


def next_future_due_after_resume(
    *,
    current_due: date,
    frequency: str,
    anchor_day: int | None,
    resume_date: date,
) -> date:
    """Skip due dates that elapsed while paused and return the next date after resume_date."""
    candidate = current_due
    while candidate <= resume_date:
        candidate = advance_due_date(
            candidate,
            frequency=frequency,
            anchor_day=anchor_day,
        )
    return candidate


def describe_schedule(
    *,
    amount_inr: str,
    frequency: str,
    anchor_day: int | None,
    start_date: date,
    is_past_start_catchup: bool,
) -> str:
    """Return a plain-English summary of the SIP cadence and edge-case rules."""
    if frequency == "monthly":
        day_desc = f"day {anchor_day}"
        if anchor_day is not None and anchor_day >= 29:
            day_desc += " (clamped to month end in shorter months, returning to original day)"
        base = f"Rs {amount_inr} monthly on {day_desc}, starting {start_date.isoformat()}"
    else:
        base = f"Rs {amount_inr} {frequency}, starting {start_date.isoformat()}"
    if is_past_start_catchup:
        base += " (past start date accepted; catch-up due on execute-due)"
    return base
