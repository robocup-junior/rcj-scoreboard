"""Painting playing times: the pure interval helpers (#370)."""

import datetime
from types import SimpleNamespace

import pytest

from core.calendar.availability import diff, digest, paint

T = datetime.time


def row(start, end, date=datetime.date(2027, 4, 9)):
    return SimpleNamespace(starts_at=start, ends_at=end, date=date)


@pytest.mark.sweep
def test_available_joins_touching_and_overlapping_windows():
    assert paint([(T(9), T(10))], start=T(10), end=T(11), mode="available") == [(T(9), T(11))]
    assert paint([(T(9), T(10))], start=T(9, 30), end=T(12), mode="available") == [(T(9), T(12))]
    assert paint([(T(9), T(10))], start=T(11), end=T(12), mode="available") == [
        (T(9), T(10)),
        (T(11), T(12)),
    ]


@pytest.mark.sweep
def test_unavailable_over_a_whole_window_removes_it():
    assert paint(
        [(T(9), T(10)), (T(11), T(12))], start=T(8), end=T(10, 30), mode="unavailable"
    ) == [(T(11), T(12))]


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


@pytest.mark.sweep
def test_diff_creates_and_deletes_the_surplus():
    rows = [row(T(9), T(12))]
    split = diff(rows, [(T(9), T(10)), (T(11), T(12))])
    assert len(split.update) == 1 and split.create == [(T(11), T(12))]
    gone = diff(rows, [])
    assert gone.delete == rows


@pytest.mark.sweep
def test_digest_ignores_order_and_sees_changes():
    a, b = row(T(9), T(10)), row(T(11), T(12))
    assert digest([a, b]) == digest([b, a])
    assert digest([a, b]) != digest([a, row(T(11), T(12, 5))])
