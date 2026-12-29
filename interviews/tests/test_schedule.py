"""The Schedule tab: grouping teams, placing groups around busy time, and saving drafts."""

import datetime
import html
import json
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.calendar.component import plan_calendar
from core.mixins import staff_snapshot
from core.models import Field, Person, TeamEvent, tournament_tz
from core.team_events import service
from core.team_events.writes import probe_items
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from interviews import schedule as sch
from interviews.models import InterviewAssignment
from interviews.tests.factories import InterviewFactory, interviewer_user
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import event

UTC = datetime.UTC


def at(hour, minute=0):
    return datetime.datetime(2026, 12, 20, hour, minute, tzinfo=UTC)


def minutes(n):
    return datetime.timedelta(minutes=n)


def group(*teams, length=15, before=0, after=0, users=()):
    return sch.Group((1,), teams, users, minutes(length), minutes(before), minutes(after))


# --- Pure planner ---------------------------------------------------------------------


def test_groups_fill_a_league_first_and_only_the_leftovers_mix_leagues():
    entries = [
        (1, "a1"),
        (1, "a2"),
        (1, "a3"),
        (1, "a4"),
        (1, "a5"),
        (2, "b1"),
        (2, "b2"),
        (2, "b3"),
    ]
    assert sch.chunk(entries, 2) == [["a1", "a2"], ["a3", "a4"], ["b1", "b2"], ["a5", "b3"]]
    assert sch.chunk(entries[:3], 4) == [["a1", "a2", "a3"]]


def test_a_group_of_two_waits_for_the_busier_team_and_other_items_keep_the_transition():
    busy = sch.Busy(
        games={2: [(at(9), at(9, 30))]},
        items={1: [(at(9, 30), at(9, 45))]},
        transition=minutes(10),
    )
    placed, _ = sch.place_groups([group(1, 2)], {7: [(at(9), at(12))]}, busy)
    # Team 2 is free from 09:40 (match + transition), team 1 from 09:55 (item + transition).
    assert placed[0].start == at(9, 55)


@pytest.mark.parametrize(
    ("windows", "busy", "expected"),
    [
        ({7: [(at(9), at(9, 10))]}, sch.Busy(), "open for less than 15 minutes"),
        ({7: [(at(9), at(10))]}, sch.Busy(rooms={7: [(at(8), at(11))]}), "taken at every time"),
        (
            {7: [(at(9), at(10))]},
            sch.Busy(games={1: [(at(8), at(11))]}),
            "matches or runs at every free room time",
        ),
        (
            {7: [(at(9), at(10))]},
            sch.Busy(users={5: [(at(8), at(11))]}, user_names={5: "Ada"}),
            "interviewer Ada is busy",
        ),
        (  # the room is taken most of the hour; the interviewer is what blocks the rest
            {7: [(at(9), at(10))]},
            sch.Busy(
                rooms={7: [(at(9), at(9, 40))]},
                users={5: [(at(9, 40), at(11))]},
                user_names={5: "Ada"},
            ),
            "interviewer Ada is busy",
        ),
    ],
)
def test_what_blocked_a_group_is_named(windows, busy, expected):
    placed, failed = sch.place_groups([group(1, users=(5,))], windows, busy)
    assert placed == []
    assert expected in failed[0].reason


# --- Planning a tournament ------------------------------------------------------------


@pytest.fixture
def world(tournament, league):
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    room = FieldFactory(
        tournament=tournament, name="Room 1", short_name="R1", group=Field.Group.ROOM
    )
    teams = [TeamFactory(league=league, name=f"Team {n}") for n in (1, 2, 3)]
    interview = InterviewFactory(league=league, duration_minutes=15, teams_per_interview=1)
    interviewers = [interviewer_user(tournament) for _ in range(2)]
    for team in teams:
        for user in interviewers:
            InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)
    return {
        "tournament": tournament,
        "league": league,
        "room": room,
        "teams": teams,
        "interview": interview,
        "interviewers": interviewers,
    }


def run(
    w,
    *,
    save,
    interviews=None,
    rooms=None,
    start=datetime.time(9),
    end=datetime.time(12),
    replace=False,
):
    """Preview, and with ``save`` press Schedule on what the preview planned."""
    chosen = interviews or [w["interview"]]
    plan = sch.preview(
        w["tournament"],
        chosen,
        rooms if rooms is not None else [w["room"]],
        [w["tournament"].start_date],
        start,
        end,
        replace=replace,
    )
    if save:
        posted = json.dumps(sch.slots_json(w["tournament"], plan.slots))
        sch.apply(w["tournament"], chosen, posted, replace=replace, save=True)
    return plan


def local(w, moment):
    return moment.astimezone(tournament_tz(w["tournament"])).strftime("%H:%M")


@pytest.mark.django_db
def test_the_plan_goes_around_matches_groups_teams_and_says_what_does_not_fit(world):
    """Previews of one world (it takes a second to build), one rule after the other; what a step
    adds is removed again. A preview writes nothing."""
    w = world
    tz = tournament_tz(w["tournament"])

    # Teams that do not fit are listed with the reason.
    plan = run(w, save=False, end=datetime.time(9, 30))
    assert len(plan.slots) == 2
    assert [name for name, _ in plan.unplaced] == ["Team 3"]
    assert "no free time in the chosen window" in plan.unplaced[0][1]
    assert [r for _, r in run(w, save=False, rooms=[]).unplaced] == ["no room chosen"] * 3

    # Slots go around a team's match with its buffers.
    w["interview"].buffer_before_minutes = 20
    w["interview"].buffer_after_minutes = 25
    w["interview"].save()
    opponent = TeamFactory(league=w["league"], name="Opponent")
    match = MatchFactory(
        stage=StageFactory(league=w["league"]),
        home_team=w["teams"][0],
        away_team=opponent,
        scheduled_start=datetime.datetime.combine(
            w["tournament"].start_date, datetime.time(9, 20), tzinfo=tz
        ),
        duration=minutes(30),
    )
    plan = run(w, save=False)
    starts = {s.teams[0].name: local(w, s.start) for s in plan.slots}
    # The opponent has the match too, so both wait until 10:15 and share the one room.
    assert starts == {
        "Opponent": "10:15",
        "Team 1": "10:30",
        "Team 2": "09:00",
        "Team 3": "09:15",
    }
    match.delete()
    opponent.delete()
    w["interview"].buffer_before_minutes = w["interview"].buffer_after_minutes = 0
    w["interview"].save()

    # An interviewer refereeing a match is not seated during it.
    person = Person.objects.get(tournament=w["tournament"], user=w["interviewers"][0])
    referee = RefereeFactory(tournament=w["tournament"], person=person)
    elsewhere = LeagueFactory(tournament=w["tournament"], abbrev="RF")
    match = MatchFactory(
        stage=StageFactory(league=elsewhere),
        home_team=TeamFactory(league=elsewhere),
        away_team=TeamFactory(league=elsewhere),
        scheduled_start=datetime.datetime.combine(
            w["tournament"].start_date, datetime.time(9), tzinfo=tz
        ),
        duration=minutes(30),
    )
    MatchRefereeFactory(match=match, referee=referee)
    plan = run(w, save=False)
    assert min(local(w, s.start) for s in plan.slots) == "09:30"
    match.delete()

    # Teams are grouped by teams per interview.
    w["interview"].teams_per_interview = 2
    w["interview"].save()
    plan = run(w, save=False)
    assert [[t.name for t in s.teams] for s in plan.slots] == [
        ["Team 1", "Team 2"],
        ["Team 3"],
    ]
    assert plan.slots[0].name == "Interview: Team 1, Team 2"
    assert not TeamEvent.objects.exists()


def publish(name):
    item = TeamEvent.objects.get(name=name)
    item.published_at = timezone.now()
    item.save()


@pytest.mark.django_db
def test_the_check_before_saving_says_what_the_saved_items_clash_with(world):
    """Slots dropped on each other and on what is there, one with nobody assigned, while a draft
    and a published item are replaced: the check gives the warnings, in their order, that the
    calendar gives for the items once they are saved."""
    w = world
    tournament, (one, two, three), room = w["tournament"], w["teams"], w["room"]
    run(w, save=True, end=datetime.time(9, 30))  # Team 1 and Team 2, both replaced below
    publish("Interview: Team 1")
    late = TeamFactory(league=w["league"], name="Late")  # nobody interviews them
    event(tournament, name="Setup", leagues=[w["league"]], scheduling="avoid", hour=9)
    event(tournament, name="Photos", teams=[one, late], field=room, hour=9).staff_users.add(
        w["interviewers"][0]
    )
    MatchFactory(
        stage=StageFactory(league=w["league"]),
        home_team=two,
        away_team=three,
        field=room,
        scheduled_start=event(tournament, name="Note", scheduling="info", hour=9).ends_at,
        duration=minutes(10),
    )
    rows = sch.slots_json(tournament, run(w, save=False, replace=True).slots)
    day = tournament.start_date.isoformat()
    for row, start in zip(rows, ("09:10", "09:05", "09:20", "09:10"), strict=True):
        end = f"{start[:3]}{int(start[3:]) + 15}"
        row["start"], row["end"] = f"{day}T{start}", f"{day}T{end}"

    checked = sch.apply(tournament, [w["interview"]], json.dumps(rows), replace=True, save=False)

    sch.apply(tournament, [w["interview"]], json.dumps(rows), replace=True, save=True)
    for slot in checked:
        saved = TeamEvent.objects.get(name=slot.name, status=TeamEvent.Status.SCHEDULED)
        data, items = sch._form(slot)
        assert slot.warnings == probe_items(tournament, data, items, exclude_pk=saved.pk)[0]
    assert {warning.kind for slot in checked for warning in slot.warnings} == {
        service.AVOID_BAND,
        service.FIELD_EVENT,
        service.FIELD_GAME,
        service.STAFF_EVENT,
        service.TEAM_EVENT,
        service.TEAM_GAME,
        service.TEAM_TRANSITION,
    }


@pytest.mark.django_db
def test_slots_either_side_of_a_clock_change_clash_as_the_saved_items_do(world):
    """02:00 becomes 03:00 in Berlin that night: 20 minutes from 01:50 last until 03:10."""
    w = world
    tournament = w["tournament"]
    rows = sch.slots_json(tournament, run(w, save=False).slots)[:2]
    tournament.timezone = "Europe/Berlin"
    tournament.start_date = tournament.end_date = datetime.date(2027, 3, 28)
    tournament.save()
    for row, start, end in zip(rows, ("01:50", "03:00"), ("02:10", "03:20"), strict=True):
        row["start"], row["end"] = f"2027-03-28T{start}", f"2027-03-28T{end}"

    checked = sch.apply(tournament, [w["interview"]], json.dumps(rows), replace=False, save=False)

    for slot in checked:
        assert service.FIELD_EVENT in {warning.kind for warning in slot.warnings}


@pytest.mark.django_db
def test_a_preview_and_a_check_only_read_and_ask_as_much_for_24_slots_as_for_one(world, host):
    """The world of 24 teams takes most of a second to build."""
    w = world
    tournament, chosen = w["tournament"], [w["interview"]]
    for n in range(4, 25):
        team = TeamFactory(league=w["league"], name=f"Team {n}")
        for user in w["interviewers"]:
            InterviewAssignment.objects.create(
                interview=w["interview"], team=team, interviewer=user
            )
    run(w, save=True, end=datetime.time(15))
    publish("Interview: Team 1")
    staff = staff_snapshot(host, tournament)

    def queries(end):
        """How many statements the preview and the check of its slots send; none may write."""
        with CaptureQueriesContext(connection) as preview:
            plan = sch.preview(
                tournament,
                chosen,
                [w["room"]],
                [tournament.start_date],
                datetime.time(9),
                end,
                replace=True,
                calendar=lambda slots, without: plan_calendar(
                    tournament, staff, [(s.start, s.end, s.room) for s in slots], without=without
                ),
            )
        posted = json.dumps(sch.slots_json(tournament, plan.slots))
        with CaptureQueriesContext(connection) as check:
            sch.apply(tournament, chosen, posted, replace=True, save=False)
        sent = [q["sql"] for q in (*preview, *check)]
        assert not [sql for sql in sent if not sql.startswith("SELECT")]
        return len(plan.slots), len(preview), len(check)

    one, *alone = queries(datetime.time(9, 15))
    many, *together = queries(datetime.time(15))
    assert (one, many) == (1, 24)
    assert together == alone


# --- The page -------------------------------------------------------------------------


def _posted_items(page):
    return html.unescape(re.search(r'name="items" value="([^"]*)"', page).group(1))


@pytest.mark.django_db
def test_the_schedule_tab_previews_checks_schedules_and_warns_before_replacing(
    organizer_client, world
):
    """The tab end to end: unreadable posts go back to the preview; the preview shows the
    calendar, a probe checks a move, Schedule saves it; the next preview says what Replace
    replaces and a probe with Replace ticked clears nothing; an archived tournament offers no
    preview."""
    w = world
    url = reverse("interviews:schedule", kwargs={"slug": w["tournament"].slug})
    day = w["tournament"].start_date.isoformat()
    base = {"interviews": [w["interview"].pk], "rooms": [w["room"].pk], "days": [day]}

    sport = w["league"].league_type
    for items in ("[1]", '[{"interviews": "1", "teams": [1], "table": 1}]', "not json"):
        response = organizer_client.post(
            f"{url}?sport={sport}", {**base, "start": "09:00", "end": "12:00", "items": items}
        )
        assert response.status_code == 302
        assert "preview=1" in response.url and f"sport={sport}" in response.url
    assert not TeamEvent.objects.exists()

    query = {**base, "start": "09:00", "end": "09:30"}
    page = organizer_client.get(url, {**query, "preview": "1"}).content.decode()
    assert 'id="cal-app"' in page and 'id="plan-data"' in page  # the calendar, with the plan
    assert "Team 1" in page and "Could not be placed" in page
    assert "no free time in the chosen window" in page
    assert not TeamEvent.objects.exists()
    items = json.loads(_posted_items(page))
    items[1]["start"], items[1]["end"] = items[0]["start"], items[0]["end"]

    probe = organizer_client.post(url, {**query, "items": json.dumps(items), "probe": "1"})
    assert [i["level"] for i in probe.json()["items"]] == ["red", "red"]
    assert not TeamEvent.objects.exists()

    items[1]["start"], items[1]["end"] = f"{day}T10:00", f"{day}T10:15"
    response = organizer_client.post(url, {**query, "items": json.dumps(items)})
    assert response.status_code == 302
    assert TeamEvent.objects.filter(kind="interview").count() == 2
    assert local(w, TeamEvent.objects.get(name="Interview: Team 2").starts_at) == "10:00"

    run(w, save=True)  # the remaining team
    published = TeamEvent.objects.get(name="Interview: Team 1")
    published.published_at = datetime.datetime(2026, 11, 1, tzinfo=UTC)
    published.save()
    query = {**base, "start": "09:00", "end": "12:00", "preview": "1"}
    kept = organizer_client.get(url, query).content.decode()
    replacing = organizer_client.get(url, {**query, "replace": "on"}).content.decode()
    assert "3 teams already have an interview on the calendar (2 in a draft, 1 published)" in kept
    assert "will be deleted" not in kept and "Replace and schedule" not in kept
    assert "Schedule replaces 3 calendar items already on the calendar." in replacing
    assert "published, will be cancelled" in replacing
    assert replacing.count("draft, will be deleted") == 2
    assert 'data-confirm-label="Replace and schedule"' in replacing
    assert TeamEvent.objects.filter(status=TeamEvent.Status.SCHEDULED).count() == 3

    # Checking a move with Replace ticked clears nothing either.
    items = json.loads(_posted_items(replacing))
    probe = organizer_client.post(
        url, {**query, "replace": "on", "items": json.dumps(items), "probe": "1"}
    )
    assert probe.status_code == 200 and len(probe.json()["items"]) == 3
    assert TeamEvent.objects.filter(status=TeamEvent.Status.SCHEDULED).count() == 3
    assert TeamEvent.objects.filter(published_at__isnull=False).count() == 1

    w["tournament"].is_archived, w["tournament"].archived_at = True, timezone.now()
    w["tournament"].save()
    page = organizer_client.get(url, {"interviews": [w["interview"].pk], "preview": "1"})
    assert page.status_code == 200
    assert "The tournament is archived" in page.content.decode()
    assert 'name="preview"' not in page.content.decode()
