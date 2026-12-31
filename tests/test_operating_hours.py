from datetime import datetime, timezone

import pytest

from services.operating_hours import OperatingHours


@pytest.fixture(autouse=True)
def clear_hours(monkeypatch):
    for name in ("BOT_ACTIVE_START", "BOT_ACTIVE_END", "BOT_TIMEZONE"):
        monkeypatch.delenv(name, raising=False)


def test_disabled_by_default():
    assert OperatingHours.from_env() is None


@pytest.mark.parametrize(
    ("start", "end", "moment", "active"),
    [
        ("08:00", "23:00", "2026-01-15T06:59:59+00:00", False),
        ("08:00", "23:00", "2026-01-15T07:00:00+00:00", True),
        ("08:00", "23:00", "2026-01-15T22:00:00+00:00", False),
        ("22:00", "07:00", "2026-01-15T22:00:00+00:00", True),
        ("22:00", "07:00", "2026-01-15T06:00:00+00:00", False),
        ("08:00", "23:00", "2026-07-15T06:00:00+00:00", True),
        ("08:00", "23:00", "2026-07-15T05:59:00+00:00", False),
    ],
)
def test_daily_windows_and_dst(monkeypatch, start, end, moment, active):
    monkeypatch.setenv("BOT_ACTIVE_START", start)
    monkeypatch.setenv("BOT_ACTIVE_END", end)
    hours = OperatingHours.from_env()
    assert hours is not None
    assert hours.is_active(datetime.fromisoformat(moment)) is active


def test_custom_timezone(monkeypatch):
    monkeypatch.setenv("BOT_ACTIVE_START", "08:00")
    monkeypatch.setenv("BOT_ACTIVE_END", "09:00")
    monkeypatch.setenv("BOT_TIMEZONE", "UTC")
    hours = OperatingHours.from_env()
    assert hours is not None
    assert hours.is_active(datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc))


def _hours(monkeypatch, start, end):
    monkeypatch.setenv("BOT_ACTIVE_START", start)
    monkeypatch.setenv("BOT_ACTIVE_END", end)
    hours = OperatingHours.from_env()
    assert hours is not None
    return hours


@pytest.mark.parametrize(
    ("start", "end", "local_time", "active"),
    [
        ("22:00", "07:00", "21:59:59", False),
        ("22:00", "07:00", "22:00:00", True),
        ("22:00", "07:00", "00:00:00", True),
        ("22:00", "07:00", "06:59:59", True),
        ("22:00", "07:00", "07:00:00", False),
        ("08:00", "00:00", "23:59:59", True),
        ("08:00", "00:00", "00:00:00", False),
        ("00:00", "08:00", "00:00:00", True),
    ],
)
def test_window_boundaries(monkeypatch, start, end, local_time, active):
    hours = _hours(monkeypatch, start, end)
    moment = datetime.fromisoformat(f"2026-01-15T{local_time}+01:00")
    assert hours.is_active(moment) is active


@pytest.mark.parametrize(
    ("start", "end", "utc_moment", "active"),
    [
        # Spring forward: Rome skips 02:00-03:00
        ("08:00", "23:00", "2026-03-29T05:59:00+00:00", False),
        ("08:00", "23:00", "2026-03-29T06:00:00+00:00", True),
        ("02:30", "07:00", "2026-03-29T00:59:00+00:00", False),
        ("02:30", "07:00", "2026-03-29T01:00:00+00:00", True),
        # Fall back: 02:30 happens twice
        ("02:00", "03:00", "2026-10-25T00:30:00+00:00", True),
        ("02:00", "03:00", "2026-10-25T01:30:00+00:00", True),
        ("02:00", "03:00", "2026-10-25T02:00:00+00:00", False),
    ],
)
def test_dst_transition_days(monkeypatch, start, end, utc_moment, active):
    hours = _hours(monkeypatch, start, end)
    assert hours.is_active(datetime.fromisoformat(utc_moment)) is active


def test_current_time_is_read_in_configured_timezone(monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 15, 7, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr("services.operating_hours.datetime", FrozenDatetime)
    hours = _hours(monkeypatch, "08:00", "09:00")

    assert hours.is_active()


@pytest.mark.parametrize("zone", ["", "   "])
def test_blank_timezone_falls_back_to_rome(monkeypatch, zone):
    monkeypatch.setenv("BOT_TIMEZONE", zone)
    assert _hours(monkeypatch, "08:00", "23:00").timezone.key == "Europe/Rome"


def test_surrounding_spaces_are_ignored(monkeypatch):
    hours = _hours(monkeypatch, " 08:00 ", "23:00  ")
    assert (hours.start.hour, hours.end.hour) == (8, 23)


@pytest.mark.parametrize(
    ("start", "end", "zone"),
    [
        ("08:00", "23:00", "Europe"),
        ("08:00:00", "23:00", "Europe/Rome"),
        ("08.00", "23:00", "Europe/Rome"),
        ("08:60", "23:00", "Europe/Rome"),
        ("08:00", "", "Europe/Rome"),
        ("", "23:00", "Europe/Rome"),
        ("8:00", "23:00", "Europe/Rome"),
        ("24:00", "23:00", "Europe/Rome"),
        ("08:00", "08:00", "Europe/Rome"),
        ("08:00", "23:00", "Invalid/Zone"),
    ],
)
def test_invalid_configuration_fails(monkeypatch, start, end, zone):
    monkeypatch.setenv("BOT_ACTIVE_START", start)
    monkeypatch.setenv("BOT_ACTIVE_END", end)
    monkeypatch.setenv("BOT_TIMEZONE", zone)
    with pytest.raises(ValueError):
        OperatingHours.from_env()
