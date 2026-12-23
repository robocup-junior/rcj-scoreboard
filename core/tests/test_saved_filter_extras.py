import datetime
import zoneinfo

import pytest

from core.templatetags.saved_filter_extras import saved_when

LONDON = "Europe/London"
NOW = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=zoneinfo.ZoneInfo("UTC"))  # 13:00 BST


def when(saved_at):
    return saved_when(saved_at, LONDON, NOW)


@pytest.mark.sweep
def test_under_a_minute_is_just_now():
    assert when(NOW - datetime.timedelta(seconds=30)) == "just now"


@pytest.mark.sweep
def test_same_local_day_is_today():
    assert when(NOW - datetime.timedelta(hours=3)) == "from today, 10:00 BST"


def test_previous_local_day_is_yesterday():
    assert when(NOW - datetime.timedelta(hours=14)) == "from yesterday, 23:00 BST"  # 22:00 UTC


def test_older_shows_day_and_month():
    assert when(datetime.datetime(2026, 3, 5, 17, 40, tzinfo=zoneinfo.ZoneInfo("UTC"))) == (
        "from 5 Mar, 17:40 GMT"
    )


def test_days_are_counted_in_the_tournament_zone():
    # 23:30 UTC on the 19th is 00:30 on the 20th in London (BST): today, not yesterday.
    saved = datetime.datetime(2026, 10, 19, 23, 30, tzinfo=zoneinfo.ZoneInfo("UTC"))
    assert when(saved) == "from today, 00:30 BST"
