"""Setup templates (#310 W1): the strict loader, day resolution and applying the defaults."""

import datetime

import pytest

from core import setup_templates
from core.setup_apply import apply_template
from core.setup_templates import day_numbers
from core.tests.factories import TournamentFactory


def test_the_standard_template_has_the_decided_defaults():
    t = setup_templates.load("rcj-standard")
    assert t.ref == "rcj-standard@1"
    assert setup_templates.load("rcj-standard@1") == t
    assert t.hours == (datetime.time(9), datetime.time(17))
    assert [(b.name, b.day, b.start, b.end, b.kind, b.grid_after) for b in t.blocks] == [
        # The ceremony is an hour after the day starts, so it moves with the day's start.
        (
            "Opening ceremony",
            "first",
            datetime.timedelta(hours=1),
            datetime.timedelta(hours=1, minutes=45),
            "blocked",
            "restart",
        ),
        ("Lunch", "each", datetime.time(12), datetime.time(13), "lunch", ""),
        (
            "Award / closing ceremony",
            "last",
            datetime.time(15),
            datetime.time(16),
            "blocked",
            "keep",
        ),
    ]
    assert t.soccer.slot_minutes == 40
    assert t.soccer.transition_minutes == 15
    assert [(s.name, s.type, s.rounds, s.format, s.qualifiers) for s in t.soccer.stage_plan] == [
        ("Swiss", "swiss", "auto", None, None),
        ("Finals", "single_elim", None, "bracket", 4),
    ]


@pytest.mark.parametrize(
    ("day", "count", "expected"),
    [
        ("first", 3, [1]),
        ("last", 3, [3]),
        ("each", 3, [1, 2, 3]),
        (2, 3, [2]),
        (4, 3, []),
        ("last", 1, [1]),
    ],
)
def test_day_resolution(day, count, expected):
    assert day_numbers(day, count) == expected


@pytest.mark.django_db
class TestApply:
    def test_sets_the_tournament_level_defaults_and_records_the_template(self):
        tournament = TournamentFactory()
        apply_template(tournament, setup_templates.load("rcj-standard"))
        tournament.refresh_from_db()
        assert tournament.setup_template == "rcj-standard@1"
        assert (tournament.day_starts_at, tournament.day_ends_at) == (
            datetime.time(9),
            datetime.time(17),
        )
        schedule = tournament.schedule_template
        schedule.refresh_from_db()
        assert schedule.default_match_duration == datetime.timedelta(minutes=40)
        assert (schedule.grid_anchor, schedule.referees_per_match) == (None, 1)

    def test_hours_the_host_typed_are_kept(self):
        tournament = TournamentFactory(
            day_starts_at=datetime.time(8), day_ends_at=datetime.time(12)
        )
        apply_template(tournament, setup_templates.load("rcj-standard"), keep_hours=True)
        tournament.refresh_from_db()
        assert tournament.day_starts_at == datetime.time(8)
        assert tournament.setup_template == "rcj-standard@1"
