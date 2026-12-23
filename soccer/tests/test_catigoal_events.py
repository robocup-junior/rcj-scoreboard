"""CatiGoal interview entries become draft team events (#435 E4)."""

import datetime

import pytest

from core.fields.locations import room
from core.models import Field, League, Team, TeamEvent
from core.tests.factories import FieldFactory, UserFactory
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.params import ImportParams
from soccer.catigoal.plan import Action
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot
from soccer.models import Match
from soccer.tests.catigoal_fixtures import feed
from tests.world import module_world

pytestmark = pytest.mark.django_db

SLUG = "RCJI25"
#: Trimmed feed rows these tests need besides the stage samples: interviews (216 is the sample)
#: from two leagues (222 is a jury-only slot, no team), friendly matches, a TEAM002 match and an empty bracket slot.
KEEP = (216, 217, 218, 222, 230, 250, 182, 183, 263, 111, 154)


def plan_for(**edits):
    params = ImportParams(region_slug="germany", slug=SLUG, default_country="BR")
    return build_plan(feed(SLUG, keep=KEEP, **edits), params, load_snapshot(SLUG)), params


def run(**edits):
    plan, params = plan_for(**edits)
    return commit_plan(plan, params, actor=UserFactory())


def republish(number, stamp="2099-01-01T10:00:00", **fields):
    def edit(payload):
        for row in payload["matches"]:
            if row["number"] == number:
                row.update(fields, last_published=stamp)

    return edit


def interview_numbers():
    payload = feed(SLUG, keep=KEEP)
    return sorted(
        m.number
        for m in payload.matches
        if m.league_stage.lower().startswith("interview") and m.start
    )


@pytest.mark.sweep
def test_the_planner_lists_interview_entries_as_events_and_no_matches():
    plan, _ = plan_for()
    numbers = interview_numbers()
    assert numbers and sorted(e.number for e in plan.events) == numbers
    assert all(e.action == Action.CREATE for e in plan.events)
    assert not {m.sequence for m in plan.matches} & set(numbers)
    jury_only = next(e for e in plan.events if e.number == 222)
    assert (jury_only.name, jury_only.team_cids) == ("Interview 3", ())
    sample = next(e for e in plan.events if e.number == 216)
    assert sample.name == "Interview 1: > TEAM002 <" and sample.place == "Interview"
    assert plan.summary()["events"]["create"] == len(numbers)
    # A friendly match is not an event, and a dropped bracket placeholder never becomes one.
    friendly = [
        m.number for m in feed(SLUG, keep=KEEP).matches if "friendly" in m.league_stage.lower()
    ]
    assert friendly and not {e.number for e in plan.events} & set(friendly)
    assert any(w.kind == "placeholder_dropped" for w in plan.warnings)
    assert not any(e.number in {m.sequence for m in plan.matches} for e in plan.events)


@pytest.mark.sweep
def test_an_entry_without_a_start_is_reported_not_imported():
    plan, _ = plan_for(edit_matches=republish(216, start=None))
    assert 216 not in {e.number for e in plan.events}
    assert any(w.kind == "event_no_time" for w in plan.warnings)


def _import_once():
    return run().created["events"]


imported = module_world(_import_once)


@pytest.mark.sweep
def test_import_creates_team_less_or_linked_drafts_in_a_room_and_a_reimport_changes_nothing(
    imported,
):
    events = TeamEvent.objects.all()
    assert imported == len(interview_numbers()) == events.count()
    assert all(e.is_draft for e in events)
    sample = events.get(external_ref__catigoal__number=216)
    assert sample.place_label == "Interview" and sample.name == "Interview 1: > TEAM002 <"
    jury_only = events.get(external_ref__catigoal__number=222)
    assert jury_only.name == "Interview 3" and not jury_only.teams.exists()
    # The interview "league" is not a competitive league: no league; its pitch is a room.
    assert not sample.leagues.exists()
    assert not League.objects.filter(name__icontains="interview").exists()
    made = Field.objects.filter(name__istartswith="interview")
    assert {f.group for f in made} == {Field.Group.ROOM}
    assert sample.ends_at - sample.starts_at == datetime.timedelta(minutes=40)
    assert Match.objects.exclude(external_ref={}).count() > 0
    assert Team.objects.exists()
    # Each interview names the real team in its competitive league, not a copy in the pseudo-league.
    sample_team = sample.teams.get()
    assert sample_team.name == "TEAM002" and sample_team.league.name == "Lightweight"
    assert sample_team.external_ref["catigoal"]["id"] == 2134
    attached = [(e, t) for e in events for t in e.teams.all()]
    assert len({t.league_id for _e, t in attached}) > 1 or len(attached) > 1
    for event, team in attached:
        assert team.name.lower() in event.name.lower()
        assert team.league.tournament_id == event.tournament_id

    count = events.count()
    rooms = set(Field.objects.filter(group=Field.Group.ROOM).values_list("pk", flat=True))
    result = run()
    assert TeamEvent.objects.count() == count
    assert result.created["events"] == 0 and result.updated["events"] == 0
    assert set(Field.objects.filter(group=Field.Group.ROOM).values_list("pk", flat=True)) == rooms
    plan, _ = plan_for()
    assert {e.action for e in plan.events} == {Action.SKIP}


def test_a_republished_entry_updates_an_unchanged_event_and_a_hand_edited_one_is_listed(imported):
    event = TeamEvent.objects.get(external_ref__catigoal__number=216)
    team = Team.objects.exclude(name="TEAM002").first()
    event.teams.add(team)
    pitch = FieldFactory(tournament=event.tournament, name="Room 9")  # an existing location
    result = run(edit_matches=republish(216, pitch="Room 9"))
    assert result.updated["events"] == 1
    event.refresh_from_db()
    assert list(event.fields.all()) == [pitch]
    assert {t.name for t in event.teams.all()} == {team.name, "TEAM002"}, "attached teams kept"

    # Now hand-edited, an event is never overwritten and is listed.
    rooms = set(Field.objects.filter(group=Field.Group.ROOM).values_list("pk", flat=True))
    event.fields.set([room(event.tournament, "Room Z")])
    event.save()
    rooms.add(event.fields.get().pk)
    # A second event hand-edited by name (not by room) is protected the same way.
    other_number = next(n for n in interview_numbers() if n != 216)
    renamed = TeamEvent.objects.get(external_ref__catigoal__number=other_number)
    renamed.name = "Hand edited"
    renamed.save()

    stamp = "2099-01-02T10:00:00"

    def republish_both(payload):
        republish(216, stamp, pitch="Room 9")(payload)
        republish(other_number, stamp, pitch="Room 42")(payload)

    result = run(edit_matches=republish_both)
    event.refresh_from_db()
    renamed.refresh_from_db()
    assert event.place_label == "Room Z"
    assert renamed.name == "Hand edited" and renamed.place_label != "Room 42"
    assert result.updated["events"] == 0
    assert sum(w.kind == "event_hand_edited" for w in result.warnings) == 2
    # The refused republishes make no room of their own.
    assert set(Field.objects.filter(group=Field.Group.ROOM).values_list("pk", flat=True)) == rooms


def test_an_interview_whose_team_is_not_found_is_listed_and_left_without_one():
    def rename(payload):
        for row in payload["matches"]:
            if row["number"] == 216:
                row["team1"] = {**row["team1"], "name": "Nobody Known"}

    plan, _ = plan_for(edit_matches=rename)
    # Other interviews are unmatched too (the trimmed feed lacks their teams); ours is reported.
    [warning] = [
        w for w in plan.warnings if w.kind == "event_team_unmatched" and "Entry 216" in w.message
    ]
    assert "Nobody Known" in warning.message
    event = next(e for e in plan.events if e.number == 216)
    assert event.team_cids == ()
