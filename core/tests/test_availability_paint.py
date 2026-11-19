"""Painting playing times: the pure interval helpers (#370)."""

import datetime
from types import SimpleNamespace

from core.availability import diff, paint

T = datetime.time


def row(start, end, date=datetime.date(2027, 4, 9)):
    return SimpleNamespace(starts_at=start, ends_at=end, date=date)


def test_available_joins_touching_and_overlapping_windows():
    assert paint([(T(9), T(10))], start=T(10), end=T(11), mode="available") == [(T(9), T(11))]
    assert paint([(T(9), T(10))], start=T(9, 30), end=T(12), mode="available") == [(T(9), T(12))]
    assert paint([(T(9), T(10))], start=T(11), end=T(12), mode="available") == [
        (T(9), T(10)),
        (T(11), T(12)),
    ]


def test_unavailable_cuts_a_window_in_two():
    assert paint([(T(9), T(12))], start=T(10), end=T(11), mode="unavailable") == [
        (T(9), T(10)),
        (T(11), T(12)),
    ]


def test_unavailable_over_a_whole_window_removes_it():
    assert paint(
        [(T(9), T(10)), (T(11), T(12))], start=T(8), end=T(10, 30), mode="unavailable"
    ) == [(T(11), T(12))]


def test_painting_nothing_new_changes_nothing():
    windows = [(T(9), T(12))]
    assert paint(windows, start=T(10), end=T(11), mode="available") == windows
    assert paint(windows, start=T(13), end=T(14), mode="unavailable") == windows
    assert not diff([row(T(9), T(12))], windows)
