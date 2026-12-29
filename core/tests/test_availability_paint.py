"""Painting playing times: the pure interval helpers (#370)."""

import datetime
from types import SimpleNamespace

import pytest

from core.calendar.availability import diff, paint

T = datetime.time


def row(start, end, date=datetime.date(2027, 4, 9)):
    return SimpleNamespace(starts_at=start, ends_at=end, date=date)


def test_painting_nothing_new_changes_nothing():
    windows = [(T(9), T(12))]
    assert paint(windows, start=T(10), end=T(11), mode="available") == windows
    assert paint(windows, start=T(13), end=T(14), mode="unavailable") == windows
    assert not diff([row(T(9), T(12))], windows)


def test_bad_input_is_refused():
    with pytest.raises(ValueError):
        paint([], start=T(10), end=T(10), mode="available")
    with pytest.raises(ValueError):
        paint([], start=T(9), end=T(10), mode="maybe")
