"""One availability for every volunteer, on the person: the application fills it (whole day or
from-to times), staff edit it on the person page, and referee planning reads it (#588)."""

import datetime
import zoneinfo

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import PersonAvailability
from core.people.availability import day_picks, save_days, whole_day_hours
from core.people.models import Person
from core.people.service import give_role, referee_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import MatchReferee
from soccer.tests.factories import MatchFactory, RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db


def _local(person):
    tz = zoneinfo.ZoneInfo(person.tournament.timezone)
    return [
        f"{r.starts_at.astimezone(tz):%d %H:%M}-{r.ends_at.astimezone(tz):%H:%M}"
        for r in person.availability.order_by("starts_at")
    ]


def _hours(start=None, end=None):
    return {
        "day_starts_at": datetime.time(start) if start else None,
        "day_ends_at": datetime.time(end) if end else None,
    }


def _day(tournament, n=0):
    return tournament.start_date + datetime.timedelta(days=n)


def test_a_whole_day_is_the_tournament_hours_widened_by_the_leagues():
    tournament = TournamentFactory(**_hours(9, 17))
    LeagueFactory(tournament=tournament, **_hours(8, 12))
    LeagueFactory(tournament=tournament)  # no hours of its own: the tournament's
    assert whole_day_hours(tournament) == (datetime.time(8), datetime.time(17))


def test_a_whole_day_without_any_hours_is_the_whole_calendar_day():
    tournament = TournamentFactory(**_hours())
    person = PersonFactory(tournament=tournament)
    save_days(person, {_day(tournament): None})
    assert _local(person) == [f"{_day(tournament):%d} 00:00-00:00"]
    assert day_picks(person) == {_day(tournament): None}


def test_whole_days_and_from_to_times_are_stored_per_day():
    tournament = TournamentFactory(**_hours(9, 17))
    person = PersonFactory(tournament=tournament)
    afternoon = (datetime.time(10), datetime.time(13, 30))
    save_days(person, {_day(tournament, 0): None, _day(tournament, 2): afternoon})
    assert _local(person) == [
        f"{_day(tournament, 0):%d} 09:00-17:00",
        f"{_day(tournament, 2):%d} 10:00-13:30",
    ]
    assert day_picks(person) == {_day(tournament, 0): None, _day(tournament, 2): afternoon}


def test_saving_again_keeps_what_is_the_same_and_replaces_the_rest():
    tournament = TournamentFactory(**_hours(9, 17))
    person = PersonFactory(tournament=tournament)
    save_days(person, {_day(tournament, 0): None, _day(tournament, 1): None})
    kept = person.availability.order_by("starts_at").first()
    morning = (datetime.time(9), datetime.time(12))
    save_days(person, {_day(tournament, 0): None, _day(tournament, 1): morning})
    assert person.availability.filter(pk=kept.pk).exists()
    assert _local(person)[1].endswith("09:00-12:00")
    save_days(person, {})
    assert not person.availability.exists()


def test_only_the_asked_days_are_rewritten():
    """A day with two windows (painted in the calendar) survives a save that did not touch it."""
    tournament = TournamentFactory(**_hours(9, 17))
    person = PersonFactory(tournament=tournament)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = _day(tournament, 0)
    for start, end in ((9, 12), (14, 18)):
        PersonAvailability.objects.create(
            person=person,
            starts_at=datetime.datetime.combine(day, datetime.time(start), tzinfo=tz),
            ends_at=datetime.datetime.combine(day, datetime.time(end), tzinfo=tz),
        )
    save_days(person, {_day(tournament, 1): None}, days={_day(tournament, 1)})
    assert len(_local(person)) == 3


def test_a_window_must_touch_the_tournament():
    tournament = TournamentFactory()
    person = PersonFactory(tournament=tournament)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(_day(tournament, -10), datetime.time(9), tzinfo=tz)
    row = PersonAvailability(
        person=person, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    with pytest.raises(ValidationError):
        row.full_clean()


# -- the application ----------------------------------------------------------------------


@pytest.fixture
def volunteer(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


def _apply(client, tournament, **extra):
    role = RoleFactory(tournament=tournament, name="Runner")
    return client.post(
        reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug}),
        {"first_name": "Grace", "last_name": "Hopper", f"wish_roles_{role.pk}": "1", **extra},
    )


def test_a_ticked_day_without_times_is_the_whole_day(client, volunteer, public_tournament):
    public_tournament.day_starts_at = datetime.time(9)
    public_tournament.day_ends_at = datetime.time(17)
    public_tournament.save()
    day = _day(public_tournament, 1)
    _apply(client, public_tournament, available_days=[day.isoformat()])
    assert _local(Person.objects.get(user=volunteer)) == [f"{day:%d} 09:00-17:00"]


def test_a_ticked_day_with_times_is_that_window(client, volunteer, public_tournament):
    day = _day(public_tournament, 0)
    iso = day.isoformat()
    _apply(
        client,
        public_tournament,
        available_days=[iso],
        **{f"from_{iso}": "10:15", f"to_{iso}": "14:00"},
    )
    assert _local(Person.objects.get(user=volunteer)) == [f"{day:%d} 10:15-14:00"]


def test_times_of_a_day_that_is_not_ticked_are_ignored(client, volunteer, public_tournament):
    iso = _day(public_tournament, 0).isoformat()
    other = _day(public_tournament, 1).isoformat()
    _apply(
        client,
        public_tournament,
        available_days=[other],
        **{f"from_{iso}": "10:15", f"to_{iso}": "9:00"},
    )
    assert len(_local(Person.objects.get(user=volunteer))) == 1


@pytest.mark.parametrize(
    "times, field",
    [
        ({"from": "10:00"}, "to"),
        ({"to": "10:00"}, "from"),
        ({"from": "12:00", "to": "10:00"}, "to"),
    ],
)
def test_a_ticked_day_needs_both_times_in_order_or_none(
    client, volunteer, public_tournament, times, field
):
    iso = _day(public_tournament, 0).isoformat()
    response = _apply(
        client,
        public_tournament,
        available_days=[iso],
        **{f"{part}_{iso}": value for part, value in times.items()},
    )
    assert response.status_code == 200
    assert f"{field}_{iso}" in response.context["form"].errors
    assert not Person.objects.filter(user=volunteer).exists()


def test_the_review_page_lists_the_days_and_times(client, client_for, volunteer, public_tournament):
    iso = _day(public_tournament, 0).isoformat()
    _apply(
        client,
        public_tournament,
        available_days=[iso, _day(public_tournament, 1).isoformat()],
        **{f"from_{iso}": "10:00", f"to_{iso}": "12:00"},
    )
    page = client_for("host").get(
        reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    )
    html = page.content.decode()
    assert "10:00-12:00" in html and "whole day" in html


def test_the_person_page_edits_availability_and_keeps_untouched_days(
    host_client, public_tournament
):
    tournament = public_tournament
    person = PersonFactory(tournament=tournament, email="")
    save_days(person, {_day(tournament, 0): None})
    iso = _day(tournament, 1).isoformat()
    url = reverse("tournament:person_edit", kwargs={"slug": tournament.slug, "pk": person.pk})
    data = {
        "first_name": person.first_name,
        "last_name": person.last_name,
        "available_days": [_day(tournament, 0).isoformat(), iso],
        f"from_{iso}": "08:00",
        f"to_{iso}": "11:00",
    }
    assert host_client.post(url, data).status_code == 302
    person = Person.objects.get(pk=person.pk)
    assert list(day_picks(person)) == [_day(tournament, 0), _day(tournament, 1)]
    assert _local(person)[1].endswith("08:00-11:00")


def test_an_approved_person_applying_again_changes_only_the_days_that_differ():
    """Days they did not tick stay, a day with several windows stays when the application says
    the same as its span, and a day they set differently is replaced."""
    from core.people.applications import record_application

    tournament = TournamentFactory(**_hours(9, 17))
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, status=Person.Status.APPROVED)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    first, second, third = (_day(tournament, n) for n in range(3))
    for day, start, end in ((first, 9, 12), (first, 14, 17), (second, 9, 17)):
        PersonAvailability.objects.create(
            person=person,
            starts_at=datetime.datetime.combine(day, datetime.time(start), tzinfo=tz),
            ends_at=datetime.datetime.combine(day, datetime.time(end), tzinfo=tz),
        )
    before = list(person.availability.order_by("starts_at").values_list("pk", flat=True))
    record_application(
        tournament,
        user,
        first_name="A",
        last_name="B",
        availability={
            first: None,  # the whole day: what its two windows span
            third: (datetime.time(10), datetime.time(12)),
        },
    )
    after = list(person.availability.order_by("starts_at").values_list("pk", flat=True))
    assert after[:3] == before  # day one's two windows and day two's stay, untouched
    assert len(after) == 4 and _local(person)[3].endswith("10:00-12:00")


# -- who reads it -------------------------------------------------------------------------


def test_a_referee_can_be_assigned_only_inside_their_persons_availability(public_tournament):
    tournament = public_tournament
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    referee = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(_day(tournament), datetime.time(10), tzinfo=tz)
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    with pytest.raises(ValidationError, match="availability"):
        MatchReferee(match=match, referee=referee).full_clean()
    save_days(referee.person, {_day(tournament): None})
    MatchReferee(match=match, referee=referee).full_clean()  # the whole day covers 10:00


def test_giving_the_referee_role_never_copies_hours(public_tournament):
    tournament = public_tournament
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    LeagueFactory(tournament=tournament, league_type="soccer")
    person = PersonFactory(tournament=tournament)
    give_role(person, referee_role(tournament))
    assert person.referee.active and not person.availability.exists()


def test_the_application_draws_one_row_per_day_with_its_tick_and_times(
    client, volunteer, public_tournament
):
    html = client.get(
        reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})
    ).content.decode()
    assert html.count("data-avail-day") == 3
    assert 'type="checkbox" name="available_days"' in html
    assert "Times (optional)" not in html and "<select" not in html.split("availability")[1]
