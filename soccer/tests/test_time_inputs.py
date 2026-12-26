"""Typed times take any minute, e.g. 9:22 (FE-055); only calendar drags snap to 5 minutes."""

import pytest

from interviews.schedule_views import ScheduleForm

pytestmark = pytest.mark.django_db


def test_the_interview_window_takes_any_minute(tournament):
    form = ScheduleForm(interviews=[], tournament=tournament)
    assert "step=" not in str(form["start"]) and "step=" not in str(form["end"])
    bound = ScheduleForm(
        {"interviews": [], "start": "09:22", "end": "11:07"}, interviews=[], tournament=tournament
    )
    bound.is_valid()
    assert "start" not in bound.errors and "end" not in bound.errors
