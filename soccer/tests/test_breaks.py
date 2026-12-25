import datetime

import pytest

from soccer.schedule.breaks import assess, keeps_lunch

D = datetime.datetime(2026, 11, 28, tzinfo=datetime.UTC)
SLOT = datetime.timedelta(minutes=30)


def t(h, m=0):
    return D + datetime.timedelta(hours=h, minutes=m)


WINDOW = (t(12), t(13))


def test_cascade_levels():
    assert assess([(t(11), t(12, 30))], WINDOW, SLOT).level == 1
    # No free slot in the window, but a free half hour later in their day.
    second = assess([(t(11), t(13)), (t(14), t(15))], WINDOW, SLOT)
    assert second.level == 2 and second.interval == (t(13), t(14))
    # Back to back all day.
    assert assess([(t(11), t(13, 10))], WINDOW, SLOT).level == 3


def test_keeps_lunch_only_cares_about_a_lunch_that_is_still_there():
    assert not keeps_lunch([], (t(12, 15), t(12, 45)), WINDOW, datetime.timedelta(minutes=40))
    assert keeps_lunch([(t(12), t(13))], (t(12, 15), t(12, 45)), WINDOW, SLOT)


@pytest.mark.sweep
def test_another_days_matches_do_not_count_on_this_day():
    day_two = datetime.timedelta(days=1)
    busy = [(t(12), t(13)), (t(12) + day_two, t(13) + day_two)]
    assert assess(busy, (t(12) + day_two, t(13) + day_two), SLOT).level == 3
    assert assess([(t(9), t(10)), *busy[1:]], WINDOW, SLOT).level == 1
