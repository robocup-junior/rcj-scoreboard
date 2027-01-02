"""The volunteers' duties on the to-do list (``core.people.duty_todo``): two things at the same
time, a duty outside the hours they gave, and a calendar item that starts soon short of people."""

from datetime import datetime, time, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Person, ReminderRule, TeamEvent, tournament_tz
from core.people.models import PersonAvailability
from core.scopes import staff_snapshot
from core.setup.todo import tournament_todo
from core.team_events.models import EventCategory, TeamEventReferee, TeamEventUser
from core.tests.factories import PersonFactory, StageFactory, UserFactory, make_rescue_league
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueRunFactory
from soccer.models import MatchReferee, Referee
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def at():
    """``at(2)``: two hours from now, on the quarter hour (``at(2, 30)``: and 30 minutes)."""
    base = timezone.now().replace(second=0, microsecond=0) + timedelta(days=1)
    base -= timedelta(minutes=base.minute % 15)
    return lambda hours, minutes=0: base + timedelta(hours=hours, minutes=minutes)


def _volunteer(tournament, name="Ada", **fields):
    user = UserFactory()
    PersonFactory(tournament=tournament, user=user, first_name=name, last_name="Lovelace", **fields)
    return user


def _event(tournament, start, end, *people, name="Briefing", kind="briefing", **fields):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name=name,
        kind=kind,
        starts_at=start,
        ends_at=end,
        published_at=timezone.now(),
        **fields,
    )
    for user in people:
        TeamEventUser.objects.create(teamevent=event, user=user, role="helper")
    return event


def _hours(user, tournament, start, end):
    person = user.person_records.get(tournament=tournament)
    return PersonAvailability.objects.create(person=person, starts_at=start, ends_at=end)


def _referees(stage, user, *starts):
    """``user`` (an account, or a person without one) referees a match at each of ``starts`` (written as is: the assign checks would
    refuse the overlap or the hours under test)."""
    person = (
        user
        if isinstance(user, Person)
        else user.person_records.get(tournament=stage.league.tournament)
    )
    referee = Referee.objects.create(tournament=person.tournament, person=person)
    matches = [MatchFactory(stage=stage, scheduled_start=start) for start in starts]
    with unlogged_writes("test data: a referee seated against the assign checks"):
        MatchReferee.objects.bulk_create(
            MatchReferee(match=match, referee=referee) for match in matches
        )
    return referee


def _needs(tournament, count):
    """Every Briefing needs ``count`` helpers."""
    EventCategory.objects.update_or_create(
        tournament=tournament,
        key="briefing",
        defaults={
            "label": "Briefing",
            "needs": [{"role": "helper", "label": "Helper", "count": count}],
        },
    )


def _items(tournament, viewer, step):
    grouped = tournament_todo(tournament, staff=staff_snapshot(viewer, tournament), user=viewer)
    return [item for items in grouped.values() for item in items if item.step == step]


def _dismiss(client, tournament, item):
    url = reverse("tournament:todo_dismiss", kwargs={"slug": tournament.slug})
    assert client.post(url, {"key": item.key}).status_code == 302


def test_two_things_at_the_same_time_until_dismissed_and_back_with_a_new_one(
    tournament, host, host_client, at
):
    ada = _volunteer(tournament)
    first = _event(tournament, at(0), at(1), ada, name="Briefing")
    _event(tournament, at(0, 30), at(2), ada, name="Lunch duty")
    _event(tournament, at(3), at(4), ada, name="Later")  # clashes with nothing
    [item] = _items(tournament, host, "volunteer_overlaps")
    assert item.title == "Ada Lovelace is assigned to two things at the same time"
    assert item.hint.startswith("Briefing (") and " and Lunch duty (" in item.hint
    assert item.due == first.starts_at
    assert item.url == reverse(
        "tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": first.pk}
    )
    _dismiss(host_client, tournament, item)
    [item] = _items(tournament, host, "volunteer_overlaps")
    assert item.dismissed
    _event(tournament, at(3, 30), at(5), ada, name="Ceremony")
    [item] = _items(tournament, host, "volunteer_overlaps")
    assert not item.dismissed and "Ceremony" in item.hint


def _judged_run(tournament, user, at, status):
    league = make_rescue_league(tournament)
    run = RescueRunFactory(
        stage=StageFactory(league=league, league_app="rescue", stage_type="line"),
        start_time=at(0),
        status=status,
    )
    RunPerson.objects.create(run=run, user=user, role="rescue.judge")
    _event(tournament, at(0), at(1), user)


@pytest.mark.parametrize(
    ("case", "shown"),
    [
        ("match and calendar item", True),
        ("judged run that is running", True),
        ("two matches", False),  # Soccer's to-do
        ("judged run not started", False),  # Rescue's to-do
        ("judged run late", True),  # Rescue's to-do lists it no longer
        ("referee without an account", True),
        ("judged run already scored", False),  # its slot runs on, but it is over
        ("info only", False),
        ("over", False),
    ],
)
def test_which_overlaps_count(tournament, stage, host, at, case, shown):
    ada = _volunteer(tournament)
    if case == "match and calendar item":
        _referees(stage, ada, at(0))
        _event(tournament, at(0), at(1), ada)
    elif case == "two matches":
        _referees(stage, ada, at(0), at(0, 10))
    elif case == "judged run that is running":
        _judged_run(tournament, ada, at, RescueRun.Status.RUNNING)
    elif case == "judged run not started":
        _judged_run(tournament, ada, at, RescueRun.Status.PENDING)
    elif case == "judged run late":
        started = timezone.now() - timedelta(minutes=5)
        _judged_run(tournament, ada, lambda hours: at(hours) - at(0) + started, "pending")
    elif case == "referee without an account":
        person = PersonFactory(tournament=tournament, user=None)
        referee = _referees(stage, person, at(0))
        TeamEventReferee.objects.create(teamevent=_event(tournament, at(0), at(1)), referee=referee)
    elif case == "judged run already scored":
        _judged_run(tournament, ada, at, RescueRun.Status.SCORED)
    elif case == "over":
        ago = timezone.now() - timedelta(hours=3)
        _event(tournament, ago, ago + timedelta(hours=1), ada)
        _event(tournament, ago, ago + timedelta(hours=2), ada)
    else:
        _event(tournament, at(0), at(1), ada)
        _event(tournament, at(0), at(1), ada, scheduling="info")
    assert bool(_items(tournament, host, "volunteer_overlaps")) is shown


def test_a_committee_sees_the_duties_of_its_own_leagues(tournament, league, at):
    """The organizers see every duty, a sport's committee those of its leagues."""
    rescue = make_rescue_league(tournament)
    soccer_committee = make_caller("soccer.committee", tournament)
    ada, bea = _volunteer(tournament, "Ada"), _volunteer(tournament, "Bea")
    for user, scope in ((ada, league), (bea, rescue)):
        for start in (0, 0.5):
            _event(tournament, at(start), at(start + 1), user).leagues.set([scope])
    _event(tournament, at(5), at(6), ada)  # for everybody, as is the next
    _event(tournament, at(5), at(6), ada)
    # Bea's soccer desk clashes with a Rescue item: the committee sees her, not its name.
    desk = _event(tournament, at(8), at(9), bea, name="Soccer desk")
    desk.leagues.set([league])
    _event(tournament, at(8), at(9), bea, name="Rescue desk").leagues.set([rescue])
    found = _items(tournament, soccer_committee, "volunteer_overlaps")
    items = {item.title.split()[0]: item for item in found}
    assert set(items) == {"Ada", "Bea"} and items["Ada"].hint.count(" and ") == 1
    assert [lg.pk for lg in items["Ada"].leagues] == [league.pk]
    assert "Soccer desk (" in items["Bea"].hint and " and another duty (" in items["Bea"].hint
    assert "Rescue desk" not in items["Bea"].hint
    assert [lg.pk for lg in items["Bea"].leagues] == [league.pk]
    assert items["Bea"].url == reverse(
        "tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": desk.pk}
    )
    assert len(_items(tournament, make_caller("host", tournament), "volunteer_overlaps")) == 2


def test_a_duty_outside_the_hours_they_gave_until_dismissed_and_back_with_a_new_one(
    tournament, host, host_client, at
):
    ada = _volunteer(tournament)
    _hours(ada, tournament, at(0), at(3))
    _event(tournament, at(1), at(2), ada, name="Inside")
    late = _event(tournament, at(2), at(4), ada, name="Too late")
    [item] = _items(tournament, host, "volunteer_hours")
    assert item.title == "Ada Lovelace is on duty outside the hours they gave"
    assert item.hint.startswith("Too late (") and "Inside" not in item.hint
    assert "Their hours: " in item.hint
    assert item.due == late.starts_at
    _dismiss(host_client, tournament, item)
    assert _items(tournament, host, "volunteer_hours")[0].dismissed
    _event(tournament, at(5), at(6), ada, name="Ceremony")
    assert not _items(tournament, host, "volunteer_hours")[0].dismissed


def test_the_hours_named_are_those_of_the_days_of_the_duty(tournament, host, at):
    """Also a window of several days that starts and ends on other days than the duty."""
    tz = tournament_tz(tournament)
    day = at(0).astimezone(tz).date()

    def on(days, hour):
        return datetime.combine(day + timedelta(days=days), time(hour), tzinfo=tz)

    ada = _volunteer(tournament)
    _hours(ada, tournament, on(-1, 12), on(2, 12))
    _hours(ada, tournament, on(5, 9), on(5, 17))  # another day: not named
    _event(tournament, on(0, 20), on(2, 13), ada)
    [item] = _items(tournament, host, "volunteer_hours")
    assert item.hint.count("Their hours: ") == 1 and item.hint.count(" to ") == 2


def test_a_committee_gets_hours_only_for_the_people_of_its_sports(tournament, league, at):
    """The item names the person, their hours and their page (``person_in_scope``)."""
    committee = make_caller("soccer.committee", tournament)
    for name, sport in (("Ada", "soccer"), ("Bea", "rescue")):
        user = _volunteer(tournament, name, league_type=sport)
        _hours(user, tournament, at(8), at(9))
        _event(tournament, at(0), at(1), user).leagues.set([league])
    [item] = _items(tournament, committee, "volunteer_hours")
    assert item.title.startswith("Ada ")
    assert len(_items(tournament, make_caller("host", tournament), "volunteer_hours")) == 2


@pytest.mark.parametrize("case", ["no hours", "match", "over"])
def test_which_duties_outside_the_hours_count_not(tournament, stage, host, at, case):
    ada = _volunteer(tournament)
    if case != "no hours":
        _hours(ada, tournament, at(8), at(9))
    if case == "match":  # a referee's matches are Soccer's to-do
        _referees(stage, ada, at(0))
    else:
        start = timezone.now() - timedelta(hours=2) if case == "over" else at(0)
        _event(tournament, start, start + timedelta(hours=1), ada)
    assert _items(tournament, host, "volunteer_hours") == []


def test_a_calendar_item_that_starts_soon_short_of_people(tournament, host, host_client, at):
    _needs(tournament, 2)
    event = _event(tournament, timezone.now() + timedelta(hours=2), at(2))
    _event(tournament, at(1), at(2))  # starts in more than a day
    [item] = _items(tournament, host, "volunteer_staffing")
    assert item.title == "Briefing needs 2 more people"
    assert "Empty seats: Helper (2)." in item.hint and item.due == event.starts_at
    ada = _volunteer(tournament)
    seat = TeamEventUser.objects.create(teamevent=event, user=ada, role="helper")
    [item] = _items(tournament, host, "volunteer_staffing")
    assert item.title == "Briefing needs 1 more person"
    _dismiss(host_client, tournament, item)
    seat.delete()  # another seat is empty again
    [item] = _items(tournament, host, "volunteer_staffing")
    assert not item.dismissed
    ReminderRule.objects.create(
        tournament=tournament, category="todo.volunteer_staffing", reminders=[{"before": 2880}]
    )
    assert len(_items(tournament, host, "volunteer_staffing")) == 2


def test_an_interview_is_none_of_these_duties(tournament, host):
    """The seeded Interview category needs two interviewers; the interviews have to-dos of
    their own. The one filter leaves interviews out of all three sources."""
    start = timezone.now() + timedelta(hours=1)
    ada = _volunteer(tournament)
    _hours(ada, tournament, start + timedelta(hours=8), start + timedelta(hours=9))
    _event(tournament, start, start + timedelta(hours=1), ada)
    interview = _event(
        tournament, start, start + timedelta(hours=1), name="Interview", kind="interview"
    )
    TeamEventUser.objects.create(teamevent=interview, user=ada, role="interviewer")
    assert _items(tournament, host, "volunteer_staffing") == []
    assert _items(tournament, host, "volunteer_overlaps") == []
    assert [i.hint.count("Interview") for i in _items(tournament, host, "volunteer_hours")] == [0]


def test_a_duty_can_be_switched_off(tournament, host, at):
    """One kind: ``core.setup.todo_rules`` owns the rule, the sources only ask it."""
    ada = _volunteer(tournament)
    _event(tournament, at(0), at(1), ada)
    _event(tournament, at(0), at(1), ada)
    assert _items(tournament, host, "volunteer_overlaps")
    ReminderRule.objects.create(
        tournament=tournament, category="todo.volunteer_overlaps", reminders=[]
    )
    assert _items(tournament, host, "volunteer_overlaps") == []


@pytest.mark.parametrize("kind", ["host", "soccer.committee"])
def test_the_dashboard_reads_as_many_queries_however_many_duties(
    tournament, league, client_for, at, kind
):
    """A committee also has its people's scope read (``people_in_scope``)."""
    _needs(tournament, 5)
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    client = client_for(kind)

    def add(name):
        user = _volunteer(tournament, name, league_type="soccer")
        _hours(user, tournament, at(8), at(9))
        _event(tournament, at(0), at(1), user).leagues.set([league])
        _event(tournament, at(0, 30), at(2), user).leagues.set([league])

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(url).status_code == 200
        return len(queries)

    add("Ada")
    client.get(url)  # first visit: preferences and other once-only rows
    before = count()
    for name in ("Bea", "Cy", "Dan"):
        add(name)
    assert count() <= before
