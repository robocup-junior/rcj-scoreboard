import datetime
import zoneinfo

from core.templatetags.form_extras import saved_when

LONDON = "Europe/London"
NOW = datetime.datetime(2026, 10, 20, 12, 0, tzinfo=zoneinfo.ZoneInfo("UTC"))  # 13:00 BST


def when(saved_at):
    return saved_when(saved_at, LONDON, NOW)


def test_days_are_counted_in_the_tournament_zone():
    # 23:30 UTC on the 19th is 00:30 on the 20th in London (BST): today, not yesterday.
    saved = datetime.datetime(2026, 10, 19, 23, 30, tzinfo=zoneinfo.ZoneInfo("UTC"))
    assert when(saved) == "from today, 00:30 BST"
