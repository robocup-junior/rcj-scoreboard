import datetime

from soccer.breaks import assess, free_gaps, has_lunch, keeps_lunch

D = datetime.datetime(2026, 11, 28, tzinfo=datetime.UTC)
SLOT = datetime.timedelta(minutes=30)


def t(h, m=0):
    return D + datetime.timedelta(hours=h, minutes=m)


WINDOW = (t(12), t(13))


def test_free_gaps_clip_and_merge():
    busy = [(t(11), t(12, 20)), (t(12, 20), t(12, 30)), (t(12, 50), t(14))]
    assert free_gaps(busy, WINDOW) == [(t(12, 30), t(12, 50))]


def test_lunch_needs_a_free_slot_inside_the_window():
    assert has_lunch([(t(11), t(12, 30))], WINDOW, SLOT)
    assert not has_lunch([(t(11), t(12, 40))], WINDOW, SLOT)


def test_cascade_levels():
    assert assess([(t(11), t(12, 30))], WINDOW, SLOT).level == 1
    # No free slot in the window, but a free half hour later in their day.
    second = assess([(t(11), t(13)), (t(14), t(15))], WINDOW, SLOT)
    assert second.level == 2 and second.interval == (t(13), t(14))
    # Back to back all day: level 3 with the longest run.
    third = assess([(t(11), t(13, 10))], WINDOW, SLOT)
    assert third.level == 3 and third.longest_run == datetime.timedelta(hours=2, minutes=10)


def test_keeps_lunch_only_cares_about_a_lunch_that_is_still_there():
    assert not keeps_lunch([], (t(12, 15), t(12, 45)), WINDOW, datetime.timedelta(minutes=40))
    assert keeps_lunch([(t(12), t(13))], (t(12, 15), t(12, 45)), WINDOW, SLOT)
