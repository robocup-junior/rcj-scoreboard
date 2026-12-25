"""The Schedule tab: grouping teams, placing groups around busy time, and saving drafts."""

import datetime
import html
import json
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.audience import Directory, effective
from core.models import Field, Person, TeamEvent, User, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from interviews import schedule as sch
from interviews.models import InterviewAssignment
from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

UTC = datetime.UTC
ADA = User(pk=5, first_name="Ada")


def at(hour, minute=0):
    return datetime.datetime(2026, 12, 20, hour, minute, tzinfo=UTC)


def minutes(n):
    return datetime.timedelta(minutes=n)


def group(*teams, length=15, before=0, after=0, users=()):
    pairs = tuple((1, team) for team in teams)
    return sch.Group(pairs, users, minutes(length), minutes(before), minutes(after))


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


@pytest.mark.sweep
def test_a_team_with_a_match_is_placed_clear_of_it_by_its_buffers():
    # The match runs 09:20-09:50. Ending 10 min before it and starting 5 min after it leaves
    # 09:55 (08:55 is before the window opens).
    busy = sch.Busy(games={1: [(at(9, 20), at(9, 50))]})
    placed, failed = sch.place_groups([group(1, before=10, after=5)], {7: [(at(9), at(12))]}, busy)
    assert [(p.start, p.end, p.room) for p in placed] == [(at(9, 55), at(10, 10), 7)]
    assert failed == []


def test_a_group_of_two_waits_for_the_busier_team_and_other_items_keep_the_transition():
    busy = sch.Busy(
        games={2: [(at(9), at(9, 30))]},
        items={1: [(at(9, 30), at(9, 45))]},
        transition=minutes(10),
    )
    placed, _ = sch.place_groups([group(1, 2)], {7: [(at(9), at(12))]}, busy)
    # Team 2 is free from 09:40 (match + transition), team 1 from 09:55 (item + transition).
    assert placed[0].start == at(9, 55)


@pytest.mark.sweep
def test_groups_run_side_by_side_in_two_rooms_then_one_after_the_other():
    placed, _ = sch.place_groups(
        [group(1), group(2), group(3)],
        {7: [(at(9), at(12))], 8: [(at(9), at(12))]},
        sch.Busy(),
    )
    assert [(p.start, p.room) for p in placed] == [(at(9), 7), (at(9), 8), (at(9, 15), 7)]


@pytest.mark.sweep
def test_one_interviewer_cannot_sit_in_two_groups_at_once():
    placed, _ = sch.place_groups(
        [group(1, users=(5,)), group(2, users=(5,))],
        {7: [(at(9), at(12))], 8: [(at(9), at(12))]},
        sch.Busy(),
    )
    assert [p.start for p in placed] == [at(9), at(9, 15)]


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
            sch.Busy(users={ADA: [(at(8), at(11))]}),
            "interviewer Ada is busy",
        ),
        (  # the room is taken most of the hour; the interviewer is what blocks the rest
            {7: [(at(9), at(10))]},
            sch.Busy(
                rooms={7: [(at(9), at(9, 40))]},
                users={ADA: [(at(9, 40), at(11))]},
            ),
            "interviewer Ada is busy",
        ),
    ],
)
def test_what_blocked_a_group_is_named(windows, busy, expected):
    placed, failed = sch.place_groups([group(1, users=(ADA,))], windows, busy)
    assert placed == []
    assert expected in failed[0][1]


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

    # An interviewer who declared a conflict with a team is not seated with it, only with others.
    first, second = w["interviewers"]
    declared = score_by_title(
        w["interview"], w["teams"][0], first, {}, conflict_declared_at=timezone.now()
    )
    seated = {s.teams[0].name: set(s.interviewers) for s in run(w, save=False).slots}
    assert seated == {"Team 1": {second}, "Team 2": {first, second}, "Team 3": {first, second}}
    declared.delete()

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


@pytest.mark.sweep
@pytest.mark.django_db
def test_saving_and_replacing_scheduled_interviews(world):
    """One world (3 teams, 2 interviewers; slow: every step plans and saves: every step plans and saves):
    posted slots outside the plan are refused, saving makes drafts with interviewer seats,
    scheduled interviews are left alone unless replaced, and mixing interviews share groups and
    are replaced one at a time. Moving a slot is checked by the tab test. Each step ends by
    clearing the calendar items it made."""
    w = world
    tournament, interview = w["tournament"], w["interview"]

    # Posted slots outside the plan are refused.
    item = sch.slots_json(tournament, run(w, save=False).slots)[0]
    stranger = TeamFactory(league=LeagueFactory(tournament=tournament, abbrev="XX"))
    bad_rows = (
        {**item, "teams": [stranger.pk]},
        {**item, "table": 0},
        {**item, "end": item["start"]},
    )
    for bad in bad_rows:
        with pytest.raises(sch.PlanError):
            sch.apply(tournament, [interview], json.dumps([bad]), save=True)
    sch.apply(tournament, [interview], json.dumps([item]), save=True)
    with pytest.raises(sch.PlanError, match="already has a calendar item"):
        sch.apply(tournament, [interview], json.dumps([item]), save=True)
    assert TeamEvent.objects.count() == 1
    TeamEvent.objects.all().delete()

    # Saving makes drafts with interviewer seats.
    plan = run(w, save=True)
    events = TeamEvent.objects.filter(kind="interview")
    assert events.count() == 3 == len(plan.slots)
    assert interview.calendar_items.count() == 3
    event = events.get(name="Interview: Team 1")
    assert event.published_at is None
    assert list(event.teams.all()) == [w["teams"][0]]
    assert list(event.fields.all()) == [w["room"]]
    seats = TeamEvent.staff_users.through.objects.filter(teamevent=event)
    assert {(s.user_id, s.role) for s in seats} == {
        (u.pk, "interviewer") for u in w["interviewers"]
    }
    # The seated interviewers are in the item's audience, so it is on their own calendar.
    directory = Directory(event.tournament)
    assert {u.pk for u in w["interviewers"]} <= effective(event).people_reached(directory).user_ids

    # Scheduled interviews are left alone unless replaced.
    published = TeamEvent.objects.get(name="Interview: Team 2")
    published.published_at = datetime.datetime(2026, 11, 1, tzinfo=UTC)
    published.save()
    TeamEvent.objects.get(name="Interview: Team 3").delete()
    again = run(w, save=True)
    assert [t.name for s in again.slots for t in s.teams] == ["Team 3"]
    assert sorted(again.kept) == [("Team 1", False), ("Team 2", True)]
    assert TeamEvent.objects.filter(kind="interview").count() == 3
    replaced = run(w, save=True, replace=True)
    assert sorted(t.name for s in replaced.slots for t in s.teams) == [
        f"Team {n}" for n in range(1, 4)
    ]
    assert len(replaced.replaced) == 3
    assert [r["name"] for r in replaced.replaced if r["published"]] == ["Interview: Team 2"]
    published.refresh_from_db()  # cancelled, a change people see with the next Publish
    assert published.status == TeamEvent.Status.CANCELLED and published.published_at
    scheduled = TeamEvent.objects.filter(kind="interview", status=TeamEvent.Status.SCHEDULED)
    assert scheduled.count() == 3 and not scheduled.filter(published_at__isnull=False).exists()
    TeamEvent.objects.all().delete()

    # Interviews that mix leagues share groups, also when a league has another interview;
    # rescheduling one keeps the teams of the other.
    other = LeagueFactory(tournament=tournament, abbrev="OT", name="Other")
    other_team = TeamFactory(league=other, name="Other 1")
    poster = InterviewFactory(league=w["league"], name="Poster", duration_minutes=15)
    talk = InterviewFactory(league=other, name="Other talk", duration_minutes=15)
    both = [interview, talk]
    for one in both:
        one.mix_leagues, one.teams_per_interview = True, 2
        one.save()
    # three teams: one leftover joins the other league's team
    plan = run(w, save=False, interviews=both)
    assert [[t.name for t in s.teams] for s in plan.slots] == [
        ["Team 1", "Team 2"],
        ["Team 3", "Other 1"],
    ]
    plan = run(w, save=False, interviews=[poster, *both])
    mixed = [[t.name for t in s.teams] for s in plan.slots if poster not in s.interviews]
    assert mixed == [["Team 1", "Team 2"], ["Team 3", "Other 1"]]

    run(w, save=True, interviews=both)
    plan = run(w, save=True, interviews=[interview], replace=True)
    assert plan.also == [("Other talk", "Interview")]
    for team in [*w["teams"], other_team]:
        assert TeamEvent.objects.filter(kind="interview", teams=team).count() == 1
    assert TeamEvent.objects.filter(kind="interview").count() == 2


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
