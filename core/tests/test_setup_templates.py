"""Setup templates (#310 W1): the strict loader, day resolution and applying the defaults."""

import copy
import datetime
import json
from pathlib import Path

import pytest
from auditlog.models import LogEntry

from core.setup import setup_templates
from core.setup.apply_template import apply_template
from core.setup.setup_templates import TemplateError, day_numbers, parse
from core.tests.factories import TournamentFactory

STANDARD = Path(setup_templates.__file__).with_name("rcj-standard.json")


def _raw():
    return json.loads(STANDARD.read_text())


def test_every_template_file_loads():
    files = sorted(STANDARD.parent.glob("*.json"))
    assert files
    assert len(setup_templates.available()) == len(files)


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


def test_the_default_template_exists():
    assert setup_templates.available()[0].key == setup_templates.DEFAULT_KEY


@pytest.mark.parametrize("name", ["", "copy:some-slug", "nope", "../x", "RCJ"])
def test_unknown_or_foreign_refs_load_nothing(name):
    assert setup_templates.load(name) is None


def _broken(mutate):
    raw = copy.deepcopy(_raw())
    mutate(raw)
    return raw


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda r: r.update(surprise=1), "unknown key"),
        (lambda r: r.pop("version"), "version is required"),
        (lambda r: r.update(version=0), "version is required"),
        (lambda r: r.update(key="Bad Key"), "key"),
        (lambda r: r["leagues"].update(preticked=["soccer_nope"]), "unknown catalog league"),
        (lambda r: r["days"].update(hours=["18:00", "09:00"]), "end after it starts"),
        (lambda r: r["days"]["blocks"][0].update(start="9am"), "not a time"),
        (lambda r: r["days"]["blocks"][0].update(kind="party"), "kind"),
        (lambda r: r["days"]["blocks"][0].update(day="sometimes"), "day must be"),
        (lambda r: r["days"]["blocks"][1].update(grid_after="restart"), "grid_after"),
        (lambda r: r["days"]["blocks"][1].update(end="11:00"), "end after it starts"),
        (lambda r: r["days"]["blocks"][0].update(end="09:45"), "both be offsets or both be times"),
        (lambda r: r["soccer"].update(referees_per_match=9), "referees_per_match"),
        (lambda r: r["soccer"]["tables"][0].update(table_type="3v3"), "table_type"),
        (lambda r: r["soccer"]["stage_plan"][0].update(type="ladder"), "type must be"),
        (lambda r: r["soccer"]["stage_plan"][0].update(rounds="many"), "whole number"),
        (lambda r: r["soccer"]["stage_plan"][1].update(format="ladder"), "format must be"),
    ],
)
def test_the_loader_is_strict(mutate, message):
    with pytest.raises(TemplateError, match=message):
        parse(_broken(mutate), source="test.json")


def test_a_non_object_is_refused():
    with pytest.raises(TemplateError):
        parse([], source="test.json")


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

    def test_the_change_log_names_the_template(self):
        tournament = TournamentFactory()
        last = LogEntry.objects.latest("pk").pk
        apply_template(tournament, setup_templates.load("rcj-standard"))
        entries = LogEntry.objects.filter(pk__gt=last)
        assert entries
        assert {e.additional_data["template"] for e in entries} == {"rcj-standard@1"}
        assert all(e.additional_data["tournament_id"] == tournament.pk for e in entries)

    def test_existing_tournaments_have_no_template(self):
        assert TournamentFactory().setup_template == ""
