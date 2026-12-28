from datetime import date

import pytest

from app.domain.sips import (
    InvalidSipScheduleError,
    advance_due_date,
    clamp_day_of_month,
    compute_initial_schedule,
    next_future_due_after_resume,
)


def test_clamp_day_of_month_handles_leap_and_non_leap_february():
    assert clamp_day_of_month(2026, 1, 31) == date(2026, 1, 31)
    assert clamp_day_of_month(2026, 2, 31) == date(2026, 2, 28)
    assert clamp_day_of_month(2024, 2, 31) == date(2024, 2, 29)
    assert clamp_day_of_month(2026, 4, 31) == date(2026, 4, 30)


def test_monthly_sip_31st_does_not_drift_after_february_or_year_end():
    schedule = compute_initial_schedule(
        frequency="monthly",
        start_date=date(2026, 1, 31),
        today=date(2026, 1, 31),
    )
    assert schedule.anchor_day_of_month == 31
    assert schedule.next_due_date == date(2026, 1, 31)
    assert schedule.is_past_start_catchup is False

    feb = advance_due_date(date(2026, 1, 31), frequency="monthly", anchor_day=31)
    assert feb == date(2026, 2, 28)

    mar = advance_due_date(feb, frequency="monthly", anchor_day=31)
    assert mar == date(2026, 3, 31)

    apr = advance_due_date(mar, frequency="monthly", anchor_day=31)
    assert apr == date(2026, 4, 30)

    may = advance_due_date(apr, frequency="monthly", anchor_day=31)
    assert may == date(2026, 5, 31)

    jan_next = advance_due_date(date(2026, 12, 31), frequency="monthly", anchor_day=31)
    assert jan_next == date(2027, 1, 31)


def test_monthly_sip_31st_in_leap_year():
    feb_leap = advance_due_date(date(2024, 1, 31), frequency="monthly", anchor_day=31)
    assert feb_leap == date(2024, 2, 29)
    mar_leap = advance_due_date(feb_leap, frequency="monthly", anchor_day=31)
    assert mar_leap == date(2024, 3, 31)


def test_monthly_sip_explicit_day_of_month_starts_on_first_matching_date_on_or_after_start():
    schedule = compute_initial_schedule(
        frequency="monthly",
        start_date=date(2026, 2, 10),
        day_of_month=31,
        today=date(2026, 2, 10),
    )
    assert schedule.anchor_day_of_month == 31
    assert schedule.next_due_date == date(2026, 2, 28)

    late_start = compute_initial_schedule(
        frequency="monthly",
        start_date=date(2026, 3, 20),
        day_of_month=10,
        today=date(2026, 3, 20),
    )
    assert late_start.next_due_date == date(2026, 4, 10)


def test_daily_and_weekly_past_yesterday_schedules():
    daily = compute_initial_schedule(
        frequency="daily",
        start_date=date(2026, 12, 28),
        today=date(2026, 12, 28),
    )
    assert daily.next_due_date == date(2026, 12, 28)
    assert advance_due_date(daily.next_due_date, frequency="daily", anchor_day=None) == date(
        2026, 12, 29
    )

    weekly_yesterday = compute_initial_schedule(
        frequency="weekly",
        start_date=date(2026, 12, 27),
        today=date(2026, 12, 28),
    )
    assert weekly_yesterday.next_due_date == date(2026, 12, 27)
    assert weekly_yesterday.is_past_start_catchup is True
    assert advance_due_date(
        weekly_yesterday.next_due_date, frequency="weekly", anchor_day=None
    ) == date(2027, 1, 3)


def test_resume_skips_missed_due_dates_and_returns_next_future_schedule_date():
    next_date = next_future_due_after_resume(
        current_due=date(2026, 1, 31),
        frequency="monthly",
        anchor_day=31,
        resume_date=date(2026, 3, 15),
    )
    assert next_date == date(2026, 3, 31)

    next_daily = next_future_due_after_resume(
        current_due=date(2026, 12, 25),
        frequency="daily",
        anchor_day=None,
        resume_date=date(2026, 12, 28),
    )
    assert next_daily == date(2026, 12, 29)


def test_rejects_invalid_sip_frequency_day_of_month_or_excessive_past_date():
    with pytest.raises(InvalidSipScheduleError):
        compute_initial_schedule(
            frequency="yearly",
            start_date=date(2026, 12, 28),
            today=date(2026, 12, 28),
        )
    with pytest.raises(InvalidSipScheduleError):
        compute_initial_schedule(
            frequency="monthly",
            start_date=date(2026, 12, 28),
            day_of_month=32,
            today=date(2026, 12, 28),
        )
    with pytest.raises(InvalidSipScheduleError):
        compute_initial_schedule(
            frequency="weekly",
            start_date=date(2020, 1, 1),
            today=date(2026, 12, 28),
            max_past_days=365,
        )
