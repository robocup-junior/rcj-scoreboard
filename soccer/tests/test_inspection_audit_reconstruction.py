"""Can every earlier inspection state be rebuilt from the audit log and the checklist versions?

Each test does something through the real views, then rebuilds the state from before it using
only ``LogEntry`` rows and ``ChecklistVersion`` rows (``rebuild`` below never reads an
``Inspection``, ``InspectionResult`` or ``InspectionCondition`` row) and compares it with
what the database held then. A case with a real gap is written as the complete expectation and
marked ``xfail(strict=True)`` with what is lost.
"""

import datetime as dt
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.activity import tournament_entries
from core.models import StaffGrant
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import (
    ChecklistVersion,
    Inspection,
    InspectionCondition,
    InspectionPoint,
    InspectionResult,
    Robot,
)
from inspection.nav import team_url
from inspection.service import tournament_today
from inspection.tests.editor import editor_data
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import match_occasion
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

CREATE, UPDATE, DELETE = LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE

# Entry-league infrared checklist: has a battery item (its answer is a JSON ``inputs`` blob).
FIRST = {
    "result": "conditional",
    "notes": "first look",
    "conditions": "Tape the handle\nRe-weigh",
    "crit_dimensions_ok": "true",
    "crit_weight_g": "1400",
    "crit_battery_v_cell_type": "lipo",
    "crit_battery_v_cells": "3",
    "crit_handle": "false",
}
SECOND = {
    "result": "fail",
    "notes": "second look",
    "conditions": "Re-weigh",
    "crit_dimensions_ok": "false",
    "crit_weight_g": "1600",
    "crit_battery_v_measured": "12.6",
    "crit_battery_v_cell_type": "lipo",
    "crit_handle": "true",
}


# --- who and what the tests act on --------------------------------------------------------


def url(name, tournament, **kw):
    if name.startswith("inspection_checklist"):
        name = f"inspection:{name.removeprefix('inspection_')}"
    else:
        name = f"soccer:{name}"
    return reverse(name, kwargs={"slug": tournament.slug, **kw})


def robot_url(team, number=1):
    return team_url(team.league.tournament.slug, team, number)


def staff_client(tournament, role):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    client = Client()
    client.force_login(user)
    client.user = user
    return client


def host_client_for(tournament):
    client = Client()
    client.user = make_caller("host", tournament)
    client.force_login(client.user)
    return client


@pytest.fixture
def world(tournament, league, stage):
    LeagueInspectionFactory(league=league, category="entry_ir", robots_per_team=2)
    team = TeamFactory(league=league)
    point = InspectionPoint.objects.get(league=league)
    return SimpleNamespace(
        tournament=tournament,
        league=league,
        stage=stage,
        team=team,
        checklist=point.checklist,
        inspector=staff_client(tournament, "soccer.inspector"),
        inspector2=staff_client(tournament, "soccer.inspector"),
        committee=staff_client(tournament, "soccer.committee"),
        committee2=staff_client(tournament, "soccer.committee"),
        host=host_client_for(tournament),
    )


def save(client, team, data, number=1, **extra):
    if extra.get("match"):
        extra["occasion"] = match_occasion(Match.objects.get(code=extra.pop("match")))
    resp = client.post(robot_url(team, number), {**data, "robot": number, **extra})
    assert resp.status_code == 302, resp.content[:300]
    robot = Robot.objects.get(team=team, number=number)
    day = extra.get("date")
    qs = Inspection.objects.filter(robot=robot, occasion="")
    if day:
        qs = qs.filter(inspection_date=day)
    return (
        qs.get()
        if not extra.get("occasion")
        else Inspection.objects.get(robot=robot, occasion=extra["occasion"])
    )


def mark():
    """The log's high-water mark: everything written later is 'after'."""
    return LogEntry.objects.latest("pk").pk


# --- what the database holds (the expected side) -------------------------------------------


def _id(value):
    return None if value in (None, "None", "") else str(value)


def _bool(value):
    return {"True": True, "False": False, True: True, False: False}.get(value)


def _num(value):
    return None if value in (None, "None", "") else Decimal(str(value))


def _when(value):
    if value in (None, "None", ""):
        return None
    when = value if isinstance(value, dt.datetime) else parse_datetime(str(value))
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


def _answer(inputs, value_number, value_bool, value_choice, passed):
    return {
        "number": _num(value_number),
        "bool": _bool(value_bool),
        "choice": value_choice or "",
        "passed": _bool(passed),
        "inputs": inputs,
    }


def _condition(text, position, met_at, met_by, met_occasion, met_via):
    return {
        "text": text,
        "position": int(position),
        "met_at": _when(met_at),
        "met_by": _id(met_by),
        "met_occasion": _id(met_occasion),
        "met_via": met_via or "",
    }


def snapshot(inspection):
    """The record as the database holds it now (read through the ORM, the expected side)."""
    inspection = Inspection.objects.get(pk=inspection.pk)
    return {
        "pk": inspection.pk,
        "robot": _id(inspection.robot_id),
        "date": str(inspection.inspection_date),
        "occasion": _id(inspection.occasion),
        "result": inspection.result,
        "notes": inspection.notes,
        "inspected_by": _id(inspection.inspected_by_id),
        "checklist_version": inspection.checklist_version_id,
        "cleared_at": _when(inspection.cleared_at),
        "cleared_by": _id(inspection.cleared_by_id),
        "cleared_how": inspection.cleared_how,
        "clear_note": inspection.clear_note,
        "answers": {
            m.criterion_key: _answer(
                m.inputs, m.value_number, m.value_bool, m.value_choice, m.passed
            )
            for m in inspection.results.all()
        },
        "conditions": [
            _condition(c.text, c.position, c.met_at, c.met_by_id, c.met_occasion, c.met_via)
            for c in inspection.conditions.order_by("position")
        ],
        "saved_at": inspection.updated_at,
        "version_items": inspection.checklist_version.items
        if inspection.checklist_version
        else None,
    }


# --- what the log and the version rows say (the reconstruction) ------------------------------


def _ct(model):
    return ContentType.objects.get_for_model(model)


def _replay(model, pk, upto, *, only_deletes=False):
    """``(state, alive, entries)`` of one row from its log entries up to the mark ``upto``."""
    state, alive, used = {}, False, []
    entries = LogEntry.objects.filter(content_type=_ct(model), object_pk=str(pk)).order_by("pk")
    if upto is not None:
        entries = entries.filter(pk__lte=upto)
    for entry in entries:
        if only_deletes and entry.action != DELETE:
            continue
        changes = entry.changes_dict
        if entry.action == DELETE:
            for field, (old, _new) in changes.items():
                state.setdefault(field, old)
            alive = False
        else:
            for field, value in (entry.additional_data.get("unchanged") or {}).items():
                state.setdefault(field, value)
            for field, (_old, new) in changes.items():
                state[field] = new
            alive = True
        used.append(entry)
    return state, alive, used


def _children(model, inspection_pk, upto, only_deletes=False):
    """Primary keys of ``model`` rows that the log says belonged to the inspection."""
    action = DELETE if only_deletes else CREATE
    entries = LogEntry.objects.filter(content_type=_ct(model), action=action).order_by("pk")
    if upto is not None:
        entries = entries.filter(pk__lte=upto)
    out = []
    for entry in entries:
        field = entry.changes_dict.get("inspection")
        if field and str(field[0 if only_deletes else 1]) == str(inspection_pk):
            out.append(entry.object_pk)
    return out


def rebuild(inspection_pk, upto, *, only_deletes=False):
    """The inspection as it stood at log mark ``upto``: from log entries and version rows only."""
    state, _alive, used = _replay(Inspection, inspection_pk, upto, only_deletes=only_deletes)
    if not state:
        return None
    answers, conditions, stamps = {}, [], [e.timestamp for e in used]
    for pk in _children(InspectionResult, inspection_pk, upto, only_deletes):
        m, m_alive, m_used = _replay(InspectionResult, pk, upto, only_deletes=only_deletes)
        if not (m_alive or only_deletes):
            continue
        stamps += [e.timestamp for e in m_used]
        answers[m["criterion_key"]] = _answer(
            json.loads(m.get("inputs") or "{}"),
            m.get("value_number"),
            m.get("value_bool"),
            m.get("value_choice"),
            m.get("passed"),
        )
    for pk in _children(InspectionCondition, inspection_pk, upto, only_deletes):
        c, c_alive, c_used = _replay(InspectionCondition, pk, upto, only_deletes=only_deletes)
        if not (c_alive or only_deletes):
            continue
        stamps += [e.timestamp for e in c_used]
        conditions.append(
            _condition(
                c["text"],
                c["position"],
                c.get("met_at"),
                c.get("met_by"),
                c.get("met_occasion"),
                c.get("met_via"),
            )
        )
    version_id = _id(state.get("checklist_version"))
    version = ChecklistVersion.objects.filter(pk=version_id).first() if version_id else None
    return {
        "pk": int(inspection_pk),
        "robot": _id(state["robot"]),
        "date": state["inspection_date"],
        "occasion": _id(state.get("occasion")),
        "result": state["result"],
        "notes": state.get("notes", ""),
        "inspected_by": _id(state.get("inspected_by")),
        "checklist_version": int(version_id) if version_id else None,
        "cleared_at": _when(state.get("cleared_at")),
        "cleared_by": _id(state.get("cleared_by")),
        "cleared_how": state.get("cleared_how", ""),
        "clear_note": state.get("clear_note", ""),
        "answers": answers,
        "conditions": sorted(conditions, key=lambda c: c["position"]),
        "saved_at": max(stamps),
        "version_items": version.items if version else None,
        "last_actor": used[-1].actor_id if used else None,
    }


def assert_same(rebuilt, expected):
    """Everything the user decided to keep, field by field (times to the second)."""
    assert rebuilt is not None, "the log holds nothing for this record"
    gap = abs((rebuilt["saved_at"] - expected["saved_at"]).total_seconds())
    assert gap < 3, f"saved at {rebuilt['saved_at']} vs {expected['saved_at']}"
    skip = {"saved_at", "last_actor"}
    mine = {k: v for k, v in rebuilt.items() if k not in skip}
    theirs = {k: v for k, v in expected.items() if k not in skip}
    assert mine == theirs


# --- case 1: re-save the same day -------------------------------------------------------------


def _edit_checklist(host, world):
    """Rename an item, add one: the next save pins a newer checklist version."""
    edit = url("inspection_checklist_edit", world.tournament, pk=world.checklist.pk)
    host.post(
        edit,
        editor_data(
            world.checklist,
            edits={"weight_g": {"label": "Weight, as renamed", "unit": "g", "limit": "1500"}},
            add=[{"label": "Zip ties trimmed", "kind": "bool"}],
        ),
    )


# clause: IN-04.audit-1
def test_resaving_the_same_day_leaves_the_first_save_fully_in_the_log(world):
    first = save(world.inspector, world.team, FIRST)
    before = snapshot(first)
    assert before["answers"]["battery_v"]["inputs"]["mode"] == "cells"  # a JSON answer
    assert len(before["conditions"]) == 2
    at = mark()

    second = save(world.inspector2, world.team, SECOND)
    assert second.pk == first.pk  # one record per robot and day: the second overwrote the first
    after = snapshot(second)
    assert after["result"] == "fail" and after["notes"] == "second look"
    assert after["answers"]["battery_v"]["inputs"]["mode"] == "measured"
    # A new inspection starts empty: the Conditional's condition rows are gone (still in the log).
    assert after["conditions"] == []

    # The first save, rebuilt from the log alone, is complete...
    rebuilt = rebuild(first.pk, at)
    assert_same(rebuilt, before)
    assert rebuilt["inspected_by"] == str(world.inspector.user.pk)
    assert rebuilt["last_actor"] == world.inspector.user.pk  # attributed in the log too
    # ...and the same tool agrees with the second save, so it is the log that is complete.
    assert_same(rebuild(second.pk, mark()), after)
    assert rebuild(second.pk, mark())["last_actor"] == world.inspector2.user.pk


# clause: IN-04.audit-1
def test_the_first_saves_checklist_version_is_recoverable_when_the_second_pins_a_newer_one(world):
    first = save(world.inspector, world.team, FIRST)
    before = snapshot(first)
    at = mark()
    _edit_checklist(world.host, world)
    second = save(world.inspector2, world.team, {**SECOND, "result": "conditional"})
    assert second.checklist_version_id != first.checklist_version_id  # the second pins a newer one
    assert [c.text for c in second.conditions.all()] == ["Re-weigh"]  # "Tape the handle" deleted

    rebuilt = rebuild(first.pk, at)
    assert rebuilt["checklist_version"] == before["checklist_version"]
    assert rebuilt["version_items"] == before["version_items"]
    labels = {row["key"]: row["label"] for row in rebuilt["version_items"]}
    assert labels["weight_g"] != "Weight, as renamed"  # the label the first save was taken against
    assert "zip_ties_trimmed" not in labels
    assert_same(rebuilt, before)
    assert_same(rebuild(second.pk, mark()), snapshot(second))


# --- case 2: the criteria ----------------------------------------------------------------------


# clause: IN-04.audit-2
def test_the_version_row_keeps_the_criteria_through_every_edit_and_the_delete_flow(world):
    first = save(world.inspector, world.team, FIRST)
    v1 = first.checklist_version
    frozen = (json.loads(json.dumps(v1.items)), v1.content_hash, v1.created_at, v1.number)
    labels = [(r["key"], r["label"], r["kind"], r["position"]) for r in v1.items]
    at = mark()

    # Edited again, renamed, an item switched off, an item moved, a new item, another save.
    edit = url("inspection_checklist_edit", world.tournament, pk=world.checklist.pk)
    _edit_checklist(world.host, world)
    keys = list(world.checklist.items.values_list("key", flat=True))
    at_index = keys.index("handle")
    keys[at_index - 1], keys[at_index] = keys[at_index], keys[at_index - 1]
    world.host.post(
        edit,
        editor_data(
            world.checklist,
            name="Renamed list",
            edits={"handle": {"label": "Handle off", "active": False}},
            order=keys,
        ),
    )
    save(world.inspector2, world.team, SECOND)
    assert ChecklistVersion.objects.filter(checklist=world.checklist).count() >= 2

    # Deleted from the Checklists tab once no point uses it: the Setup tab switched the point off.
    resp = world.host.post(
        reverse("inspection:setup", kwargs={"slug": world.tournament.slug}),
        {
            "action": "remove_point",
            "league": world.league.abbrev,
            "point": InspectionPoint.objects.get(league=world.league).pk,
            "confirm": "1",
        },
    )
    assert resp.status_code == 302, resp.content[:300]
    resp = world.host.post(
        url("inspection_checklists", world.tournament),
        {"action": "delete", "checklist": world.checklist.pk},
    )
    assert resp.status_code == 302, resp.content[:300]
    world.checklist.refresh_from_db()
    assert world.checklist.archived

    def v1_now():
        row = ChecklistVersion.objects.get(pk=v1.pk)
        return (row.items, row.content_hash, row.created_at, row.number)

    assert v1_now() == frozen  # never altered, never deleted
    row = ChecklistVersion.objects.get(pk=v1.pk)
    assert [(r["key"], r["label"], r["kind"], r["position"]) for r in row.items] == labels
    assert [c.label for c in row.criteria()] == [
        r["label"] for r in v1.items if r["kind"] != "notice"
    ]
    # The log never records an update or a delete of a version row (it is written once).
    changed = LogEntry.objects.filter(content_type=_ct(ChecklistVersion)).exclude(action=CREATE)
    assert not changed.exists()
    # And the first save still points at it, by the id the log holds.
    assert rebuild(first.pk, at)["checklist_version"] == v1.pk
    created = LogEntry.objects.get(
        content_type=_ct(ChecklistVersion), object_pk=str(v1.pk), action=CREATE
    )
    assert json.loads(created.changes_dict["items"][1]) == v1.items  # even the log holds the items


# --- case 3: nobody edits an earlier day or deletes a record (IN-04.ro-2, ro-3) -----------------


def _record_of_yesterday(world):
    """A recorded inspection of an earlier day (moved there without the app)."""
    from tests.audit_guard import unlogged_writes

    first = save(world.committee, world.team, FIRST)
    yesterday = tournament_today(world.tournament) - dt.timedelta(days=1)
    with unlogged_writes("test data: the inspection is moved to yesterday"):
        Inspection.objects.filter(pk=first.pk).update(inspection_date=yesterday)
    return Inspection.objects.get(pk=first.pk), yesterday.isoformat()


# clause: IN-04.audit-3
# clause: IN-04.ro-2
def test_the_committee_cannot_correct_a_past_day(world):
    first, day = _record_of_yesterday(world)
    before = snapshot(first)
    at = mark()
    resp = world.committee2.post(robot_url(world.team), {**SECOND, "robot": 1, "date": day})
    assert resp.status_code == 403
    assert snapshot(first) == before
    assert not LogEntry.objects.filter(pk__gt=at).exists()  # nothing was written


# clause: IN-04.audit-3
# clause: IN-04.ro-3
def test_the_committee_cannot_delete_a_record(world):
    first, day = _record_of_yesterday(world)
    before = snapshot(first)
    at = mark()
    resp = world.committee.post(
        reverse(
            "inspection:team",
            kwargs={"slug": world.tournament.slug, "team_pk": world.team.pk},
        )
        + "inspection/delete/",
        {"date": day, "inspection": first.pk},
    )
    assert resp.status_code == 404
    assert snapshot(first) == before
    assert not LogEntry.objects.filter(pk__gt=at).exists()


# --- case 4: clearing and confirming conditions ---------------------------------------------------


# clause: IN-04.audit-4
def test_clearing_an_open_conditional_shows_who_when_why_and_the_state_before(world):
    first = save(world.inspector, world.team, FIRST)
    before = snapshot(first)
    assert before["cleared_at"] is None
    at = mark()
    resp = world.committee.post(
        reverse(
            "inspection:robot_clear",
            kwargs={"slug": world.tournament.slug, "team_pk": world.team.pk},
        ),
        {"robot": 1, "inspection": first.pk, "clear_note": "Taped and re-weighed"},
    )
    assert resp.status_code == 302
    assert_same(rebuild(first.pk, at), before)  # open, uncleared, both conditions unmet
    entry = LogEntry.objects.filter(
        content_type=_ct(Inspection), object_pk=str(first.pk), action=UPDATE, pk__gt=at
    ).get()
    changes = entry.changes_dict
    assert entry.actor_id == world.committee.user.pk  # who
    assert changes["cleared_by"][1] == str(world.committee.user.pk)
    assert abs((_when(changes["cleared_at"][1]) - entry.timestamp).total_seconds()) < 3  # when
    assert changes["clear_note"][1] == "Taped and re-weighed"  # why
    assert changes["cleared_how"][1] == "committee"
    assert _when(changes["cleared_at"][0]) is None  # the state before
    after = rebuild(first.pk, mark())
    assert after["cleared_how"] == "committee" and after["cleared_by"] == str(
        world.committee.user.pk
    )


# clause: IN-04.audit-4
def test_a_condition_confirmed_at_the_match_is_logged_with_who_when_where_and_before(world):
    match = MatchFactory(
        stage=world.stage, home_team=world.team, away_team=TeamFactory(league=world.league)
    )
    one_condition = {**FIRST, "conditions": "Tape the handle"}
    first = save(world.inspector, world.team, one_condition)
    before = snapshot(first)
    at = mark()
    condition = first.conditions.get()
    resp = world.host.post(
        reverse(
            "soccer:match_inspection_confirm",
            kwargs={"slug": world.tournament.slug, "number": match.number},
        ),
        {"condition": [condition.pk]},
    )
    assert resp.status_code == 302
    assert_same(rebuild(first.pk, at), before)  # the condition still unmet, the record open
    entry = LogEntry.objects.get(
        content_type=_ct(InspectionCondition), object_pk=str(condition.pk), action=UPDATE, pk__gt=at
    )
    changes = entry.changes_dict
    assert entry.actor_id == world.host.user.pk
    assert changes["met_by"][1] == str(world.host.user.pk)
    assert abs((_when(changes["met_at"][1]) - entry.timestamp).total_seconds()) < 3
    assert changes["met_occasion"][1] == match_occasion(match)  # where it was confirmed
    assert changes["met_via"][1] == "web"
    assert _when(changes["met_at"][0]) is None
    cleared = LogEntry.objects.get(
        content_type=_ct(Inspection), object_pk=str(first.pk), action=UPDATE, pk__gt=at
    )
    assert cleared.changes_dict["cleared_how"][1] == "conditions_met"
    assert_same(rebuild(first.pk, mark()), snapshot(first))


# --- case 5: removing a robot, a team, a match -----------------------------------------------------


def _removed_with(upto, parent_model, parent_pk, inspection, before, tournament, actor):
    """Every row of the record has a DELETE entry after ``upto``, scoped to the tournament,
    and the parent's own DELETE entry (the cascade's cause) is in the same run."""
    assert not Inspection.objects.filter(pk=inspection.pk).exists()
    deletes = LogEntry.objects.filter(pk__gt=upto, action=DELETE)
    assert {e.additional_data["tournament_id"] for e in deletes} == {tournament.pk}
    models = {e.content_type.model: [] for e in deletes}
    for e in deletes:
        models[e.content_type.model].append(e)
    assert [e.object_pk for e in models["inspection"]] == [str(inspection.pk)]
    assert len(models["inspectionresult"]) == len(before["answers"])
    assert len(models["inspectioncondition"]) == len(before["conditions"])
    parent = [e for e in deletes if e.content_type == _ct(parent_model)]
    assert [e.object_pk for e in parent] == [str(parent_pk)]
    assert {e.actor_id for e in deletes} == {actor.user.pk}
    # Content: complete from the earlier entries, and from the delete entries alone.
    assert_same(rebuild(inspection.pk, upto), before)
    assert_same(rebuild(inspection.pk, None, only_deletes=True), before)
    return deletes


def _loaded_robot(world, number=2):
    return save(world.inspector, world.team, FIRST, number=number)


# clause: IN-04.audit-5
def test_removing_a_robot_keeps_its_inspection_in_the_log(world):
    inspection = _loaded_robot(world)
    before = snapshot(inspection)
    robot = inspection.robot
    profile = world.league.inspection_setup
    profile.robots_per_team = 1
    profile.save()
    at = mark()
    resp = world.host.post(
        url("inspection_surplus_robots", world.tournament, abbrev=world.league.abbrev),
        {"robot": [robot.pk]},
    )
    assert resp.status_code == 302
    assert not Robot.objects.filter(pk=robot.pk).exists()
    _removed_with(at, Robot, robot.pk, inspection, before, world.tournament, world.host)


# clause: IN-04.audit-5
def test_removing_a_team_keeps_its_inspection_in_the_log(world):
    inspection = _loaded_robot(world, number=1)
    before = snapshot(inspection)
    robot, team = inspection.robot, world.team
    at = mark()
    resp = world.host.post(
        reverse(
            "tournament:team_delete",
            kwargs={"slug": world.tournament.slug, "abbrev": world.league.abbrev, "pk": team.pk},
        )
    )
    assert resp.status_code == 302
    deletes = _removed_with(
        at, type(team), team.pk, inspection, before, world.tournament, world.host
    )
    assert [e.object_pk for e in deletes if e.content_type == _ct(Robot)] == [str(robot.pk)]


# clause: IN-04.audit-5
def test_removing_a_match_keeps_its_pregame_inspection_in_the_log(tournament, league, stage):
    LeagueInspectionFactory(
        league=league, category="entry_ir", robots_per_team=1, mode="every_game"
    )
    team = TeamFactory(league=league)
    RobotFactory(team=team, number=1)
    match = MatchFactory(
        stage=stage,
        home_team=team,
        scheduled_start=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
    )
    inspector = staff_client(tournament, "soccer.inspector")
    inspection = save(inspector, team, FIRST, match=match.code)
    before = snapshot(inspection)
    assert before["occasion"] == match_occasion(match)
    host = host_client_for(tournament)
    at = mark()
    resp = host.post(
        reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
    )
    assert resp.status_code in (200, 302)
    assert not Match.objects.filter(pk=match.pk).exists()
    _removed_with(at, Match, match.pk, inspection, before, tournament, host)


def _pregame_world(tournament, league, stage, **match_kw):
    LeagueInspectionFactory(
        league=league, category="entry_ir", robots_per_team=1, mode="every_game"
    )
    team = TeamFactory(league=league)
    RobotFactory(team=team, number=1)
    match = MatchFactory(
        stage=stage,
        home_team=team,
        scheduled_start=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        **match_kw,
    )
    inspector = staff_client(tournament, "soccer.inspector")
    inspection = save(inspector, team, FIRST, match=match.code)
    return match, inspection, snapshot(inspection), host_client_for(tournament)


# clause: IN-04.audit-5
# clause: IN-04.ro-11
def test_deleting_a_stage_keeps_its_matches_pregame_inspection_in_the_log(
    tournament, league, stage
):
    match, inspection, before, host = _pregame_world(tournament, league, stage)
    at = mark()
    resp = host.post(
        reverse(
            "tournament:stage_delete",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
    )
    assert resp.status_code == 302, resp.content[:300]
    assert not Match.objects.filter(pk=match.pk).exists()
    _removed_with(at, Match, match.pk, inspection, before, tournament, host)
    entry = LogEntry.objects.get(
        content_type=_ct(Inspection), object_pk=str(inspection.pk), action=DELETE, pk__gt=at
    )
    assert entry.additional_data.get("removed_with") == "match", entry.additional_data


# clause: IN-04.audit-5
# clause: IN-04.ro-11
def test_discarding_a_swiss_round_keeps_its_matches_pregame_inspection_in_the_log(
    tournament, league, stage
):
    from core.models import StageRound
    from soccer.fixtures.common import actor_context
    from soccer.fixtures.swiss import discard_unpaired_rounds
    from soccer.models import STAGE_TYPE_SWISS
    from soccer.tests.factories import make_soccer_stage

    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, league=league)
    round_ = StageRound.objects.create(stage=stage, index=2, paired_at=None)
    match, inspection, before, host = _pregame_world(tournament, league, stage, stage_round=round_)
    at = mark()
    with actor_context(host.user):
        assert discard_unpaired_rounds(stage) == 1
    assert not Match.objects.filter(pk=match.pk).exists()
    _removed_with(at, Match, match.pk, inspection, before, tournament, host)


# The inspection's own delete entry says what it was removed with (robot, team or match).
# clause: IN-04.audit-5
# clause: IN-04.ro-10
def test_a_cascade_delete_entry_itself_says_it_was_removed_by_the_cascade(world):
    inspection = _loaded_robot(world)
    robot = inspection.robot
    profile = world.league.inspection_setup
    profile.robots_per_team = 1
    profile.save()
    at = mark()
    world.host.post(
        url("inspection_surplus_robots", world.tournament, abbrev=world.league.abbrev),
        {"robot": [robot.pk]},
    )
    entry = LogEntry.objects.get(
        content_type=_ct(Inspection), object_pk=str(inspection.pk), action=DELETE, pk__gt=at
    )
    assert entry.additional_data["removed_with"] == "robot"


# --- case 6: an archived tournament -------------------------------------------------------------------


# clause: IN-04.audit-6
def test_an_archived_tournament_keeps_the_inspection_entries_readable(world):
    first = save(world.inspector, world.team, FIRST)
    before = snapshot(first)
    at = mark()
    save(world.inspector2, world.team, SECOND)
    world.tournament.is_archived = True
    world.tournament.archived_at = timezone.now()
    world.tournament.save()

    # The inspector can no longer write...
    assert world.inspector.post(robot_url(world.team), {**FIRST, "robot": 1}).status_code == 423
    # ...the entries are still in the tournament's log, on the Activity page and for a rebuild.
    shown = set(tournament_entries(world.tournament).values_list("pk", flat=True))
    mine = LogEntry.objects.filter(content_type=_ct(Inspection), object_pk=str(first.pk))
    assert mine.count() == 2 and {e.pk for e in mine} <= shown
    page = world.host.get(reverse("tournament:activity", kwargs={"slug": world.tournament.slug}))
    assert page.status_code == 200
    assert {e.pk for e in mine} & {e.pk for e in page.context["page_obj"]}
    assert_same(rebuild(first.pk, at), before)


# clause: IN-04.audit-1
def test_rows_of_a_replaced_inspection_are_not_titled_with_the_new_result(world, tournament):
    first = save(world.inspector, world.team, FIRST)
    assert first.result == "conditional"
    at = mark()
    save(world.inspector2, world.team, SECOND)  # replaces it: now a Fail
    ct = ContentType.objects.get_for_model(InspectionResult)
    deletes = LogEntry.objects.filter(pk__gt=at, content_type=ct, action=DELETE)
    assert deletes.exists()
    for entry in deletes:  # the title of the row itself
        assert "fail" not in entry.object_repr and "conditional" not in entry.object_repr
    # The record the row belongs to, as Activity names it beside the row (read at view time).
    named = str(Inspection.objects.get(pk=first.pk))
    assert "fail" not in named.lower() and "conditional" not in named.lower()
    page = world.host.get(
        reverse("tournament:activity", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert f"on {first.inspection_date}: fail" not in page
