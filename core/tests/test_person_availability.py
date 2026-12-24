"""One availability for every volunteer, on the person: the application fills it (whole day or
from-to times), staff edit it on the person page, and referee planning reads it (#588)."""

import datetime
import zoneinfo

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import PersonAvailability
from core.people.availability import (
    crossing_days,
    day_picks,
    format_window,
    save_days,
    whole_day_hours,
)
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
from core.tests.person_page_helpers import assigned as assigned
from core.tests.person_page_helpers import person_page_data
from core.tests.volunteer_form_helpers import TICK
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from soccer.models import MatchReferee
from soccer.models.referee import has_covering_availability
from soccer.tests.factories import MatchFactory, RefereeFactory, RefereeLeagueEligibilityFactory
from tests.facets import facet, run_facets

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


@pytest.mark.parametrize(
    ("start", "hours", "shown"),
    [
        ((2027, 3, 3, 9), 8, "Wed 3 Mar 09:00-17:00 CET"),
        ((2027, 3, 5, 20), 6, "Fri 5 Mar 20:00 - Sat 6 Mar 02:00 CET"),
        ((2027, 3, 27, 22), 8, "Sat 27 Mar 22:00 CET - Sun 28 Mar 07:00 CEST"),
    ],
)
def test_a_window_names_its_days_and_its_zone(start, hours, shown):
    tz = zoneinfo.ZoneInfo("Europe/Berlin")
    begin = datetime.datetime(*start, tzinfo=tz).astimezone(datetime.UTC)
    assert format_window(begin, begin + datetime.timedelta(hours=hours), tz) == shown


def facet_a_whole_day_is_the_tournament_hours_widened_by_the_leagues():
    tournament = TournamentFactory(**_hours(9, 17))
    LeagueFactory(tournament=tournament, **_hours(8, 12))
    LeagueFactory(tournament=tournament)  # no hours of its own: the tournament's
    assert whole_day_hours(tournament) == (datetime.time(8), datetime.time(17))


def facet_a_whole_day_without_any_hours_is_the_whole_calendar_day():
    tournament = TournamentFactory(**_hours())
    person = PersonFactory(tournament=tournament)
    save_days(person, {_day(tournament): None})
    assert _local(person) == [f"{_day(tournament):%d} 00:00-00:00"]
    assert day_picks(person) == {_day(tournament): None}


def facet_whole_days_and_from_to_times_are_stored_per_day():
    tournament = TournamentFactory(**_hours(9, 17))
    person = PersonFactory(tournament=tournament)
    afternoon = (datetime.time(10), datetime.time(13, 30))
    save_days(person, {_day(tournament, 0): None, _day(tournament, 2): afternoon})
    assert _local(person) == [
        f"{_day(tournament, 0):%d} 09:00-17:00",
        f"{_day(tournament, 2):%d} 10:00-13:30",
    ]
    assert day_picks(person) == {_day(tournament, 0): None, _day(tournament, 2): afternoon}


def facet_saving_again_keeps_what_is_the_same_and_replaces_the_rest():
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


def facet_only_the_asked_days_are_rewritten():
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


def facet_a_window_must_touch_the_tournament():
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


def _apply(client, tournament, **extra):
    role = RoleFactory(tournament=tournament, name="Runner")
    return client.post(
        reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug}),
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            **TICK,
            f"wish_roles_{role.pk}": "1",
            **extra,
        },
    )


def facet_a_ticked_day_without_times_is_the_whole_day(client, volunteer, public_tournament):
    public_tournament.day_starts_at = datetime.time(9)
    public_tournament.day_ends_at = datetime.time(17)
    public_tournament.save()
    day = _day(public_tournament, 1)
    _apply(client, public_tournament, available_days=[day.isoformat()])
    assert _local(Person.objects.get(user=volunteer)) == [f"{day:%d} 09:00-17:00"]


def facet_a_ticked_day_with_times_is_that_window(client, volunteer, public_tournament):
    day = _day(public_tournament, 0)
    iso = day.isoformat()
    _apply(
        client,
        public_tournament,
        available_days=[iso],
        **{f"from_{iso}": "10:15", f"to_{iso}": "14:00"},
    )
    assert _local(Person.objects.get(user=volunteer)) == [f"{day:%d} 10:15-14:00"]


def facet_times_of_a_day_that_is_not_ticked_are_ignored(client, volunteer, public_tournament):
    iso = _day(public_tournament, 0).isoformat()
    other = _day(public_tournament, 1).isoformat()
    _apply(
        client,
        public_tournament,
        available_days=[other],
        **{f"from_{iso}": "10:15", f"to_{iso}": "9:00"},
    )
    assert len(_local(Person.objects.get(user=volunteer))) == 1


def facet_a_ticked_day_needs_both_times_in_order_or_none(client, volunteer, public_tournament):
    for times, field in [
        ({"from": "10:00"}, "to"),  # a lone "to" is the same rule, the other way round
        ({"from": "12:00", "to": "10:00"}, "to"),
    ]:
        with facet(
            (
                times,
                field,
            )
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


def _spring_forward(tournament):
    """The tournament on the Sunday Berlin's clocks jump from 02:00 to 03:00."""
    tournament.timezone = "Europe/Berlin"
    tournament.start_date = datetime.date(2027, 3, 28)
    tournament.end_date = datetime.date(2027, 3, 29)
    tournament.save()
    return tournament.start_date.isoformat()


def facet_a_time_in_the_hour_the_clocks_skip_is_refused(client, volunteer, public_tournament):
    for times, fields in [
        ({"from": "02:30", "to": "03:00"}, {"from"}),
        ({"from": "01:00", "to": "02:15"}, {"to"}),
    ]:
        with facet(
            (
                times,
                fields,
            )
        ):
            iso = _spring_forward(public_tournament)
            response = _apply(
                client,
                public_tournament,
                available_days=[iso],
                **{f"{part}_{iso}": value for part, value in times.items()},
            )
            assert response.status_code == 200
            errors = response.context["form"].errors
            assert {part for part in ("from", "to") if f"{part}_{iso}" in errors} == fields
            assert not Person.objects.filter(user=volunteer).exists()


def facet_times_around_the_skipped_hour_save(client, volunteer, public_tournament):
    iso = _spring_forward(public_tournament)
    _apply(
        client,
        public_tournament,
        available_days=[iso],
        **{f"from_{iso}": "01:30", f"to_{iso}": "03:30"},
    )
    row = Person.objects.get(user=volunteer).availability.get()
    assert row.ends_at - row.starts_at == datetime.timedelta(hours=1)
    assert _local(Person.objects.get(user=volunteer)) == ["28 01:30-03:30"]


def facet_the_person_page_edits_availability_and_keeps_untouched_days(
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


def facet_an_approved_person_applying_again_changes_only_the_days_that_differ():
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


def facet_a_referee_can_be_assigned_only_inside_their_persons_availability(public_tournament):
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


def facet_giving_the_referee_role_never_copies_hours(public_tournament):
    tournament = public_tournament
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    LeagueFactory(tournament=tournament, league_type="soccer")
    person = PersonFactory(tournament=tournament)
    give_role(person, referee_role(tournament))
    assert person.referee.active and not person.availability.exists()


# -- hours under an assigned match, past midnight, and a replaced day (review run 4) -------------


def _reapply(tournament, user, availability):
    from core.people.applications import record_application

    return record_application(
        tournament, user, first_name="A", last_name="B", availability=availability
    )


def facet_re_applying_keeps_a_day_that_would_leave_an_assigned_match_uncovered(assigned):
    t = assigned.tournament
    person = _reapply(
        t,
        assigned.user,
        {
            _day(t, 0): (datetime.time(12), datetime.time(14)),  # the 10:00 match is not in it
            _day(t, 1): (datetime.time(13), datetime.time(15)),  # no match: replaced
        },
    )
    day0, day1 = _day(t, 0), _day(t, 1)
    picks = day_picks(person)
    assert picks[day0] is None  # still the whole day
    assert picks[day1] == (datetime.time(13), datetime.time(15))  # the old window is gone
    assert len(person.availability.filter(starts_at__date=day1)) == 1
    assert len(person.availability_kept) == 1
    assert assigned.match.code in person.availability_kept[0]


def facet_re_applying_a_different_pick_on_an_existing_day_replaces_it(public_tournament):
    from core.people.applications import record_application

    t = public_tournament
    user = UserFactory()
    person = PersonFactory(tournament=t, user=user, status=Person.Status.APPROVED)
    save_days(person, {_day(t, 0): (datetime.time(9), datetime.time(12))})
    record_application(
        t,
        user,
        first_name="A",
        last_name="B",
        availability={_day(t, 0): (datetime.time(13), datetime.time(15))},
    )
    assert _local(person) == [f"{_day(t, 0):%d} 13:00-15:00"]


def facet_a_day_with_a_window_past_midnight_is_left_alone(public_tournament):
    t = public_tournament
    user = UserFactory()
    person = PersonFactory(tournament=t, user=user, status=Person.Status.APPROVED)
    tz = zoneinfo.ZoneInfo(t.timezone)
    day = _day(t, 0)
    PersonAvailability.objects.create(
        person=person,
        starts_at=datetime.datetime.combine(day, datetime.time(20), tzinfo=tz),
        ends_at=datetime.datetime.combine(
            day + datetime.timedelta(days=1), datetime.time(2), tzinfo=tz
        ),
    )
    kept = _reapply(t, user, {day: (datetime.time(9), datetime.time(12))})
    assert _local(kept) == [f"{day:%d} 20:00-02:00"]  # the hours after midnight survive
    assert "past midnight" in kept.availability_kept[0]


def _person_page(host_client, tournament, person, **data):
    url = reverse("tournament:person_edit", kwargs={"slug": tournament.slug, "pk": person.pk})
    # As stored (a referee's card too); the box to save anyway is ticked only when a test says so.
    return host_client.post(url, person_page_data(person, **{"confirm_availability": None, **data}))


def facet_the_person_page_asks_before_taking_hours_from_under_an_assigned_match(
    host_client, assigned
):
    t, person = assigned.tournament, assigned.person
    iso1 = _day(t, 1).isoformat()
    # Day 0 unticked: the 10:00 match would be outside their hours.
    response = _person_page(host_client, t, person, available_days=[iso1])
    assert response.status_code == 400
    assert assigned.match.code in str(response.context["form"].errors["confirm_availability"])
    assert person.availability.filter(starts_at__date=_day(t, 0)).exists()  # not saved
    response = _person_page(
        host_client, t, person, available_days=[iso1], confirm_availability="keep"
    )
    assert response.status_code == 302
    assert not person.availability.filter(starts_at__date=_day(t, 0)).exists()


def facet_another_sports_committee_cannot_take_hours_from_a_referees_assigned_match(
    client_for, host_client, assigned
):
    from core.people.service import give_role, permission_role

    t, person = assigned.tournament, assigned.person
    give_role(person, permission_role(t, "rescue.judge"))  # opens their page to Rescue
    iso1 = _day(t, 1).isoformat()
    data = person_page_data(person, available_days=[iso1], confirm_availability="keep")
    url = reverse("tournament:person_edit", kwargs={"slug": t.slug, "pk": person.pk})

    response = client_for("rescue.committee").post(url, data)

    assert response.status_code == 400
    assert assigned.match.code in str(response.context["form"].errors["available_days"])
    assert person.availability.filter(starts_at__date=_day(t, 0)).exists()


def facet_the_person_page_does_not_ask_when_the_match_stays_covered(host_client, assigned):
    t, person = assigned.tournament, assigned.person
    isos = [_day(t, 0).isoformat(), _day(t, 1).isoformat()]
    iso1 = isos[1]
    response = _person_page(
        host_client,
        t,
        person,
        available_days=isos,
        **{f"from_{iso1}": "09:00", f"to_{iso1}": "12:00"},  # day 1 has no match
    )
    assert response.status_code == 302


def _past_midnight(person, day):
    tz = zoneinfo.ZoneInfo(person.tournament.timezone)
    return PersonAvailability.objects.create(
        person=person,
        starts_at=datetime.datetime.combine(day, datetime.time(20), tzinfo=tz),
        ends_at=datetime.datetime.combine(
            day + datetime.timedelta(days=1), datetime.time(2), tzinfo=tz
        ),
    )


def facet_a_window_past_midnight_shows_on_both_days_it_touches(public_tournament):
    t = public_tournament
    person = PersonFactory(tournament=t)
    _past_midnight(person, _day(t, 0))
    picks = day_picks(person)
    assert picks[_day(t, 0)] == (datetime.time(20), datetime.time(23, 59))
    assert picks[_day(t, 1)] == (datetime.time(0), datetime.time(2))
    assert crossing_days(person, {_day(t, 0), _day(t, 1), _day(t, 2)}) == {_day(t, 0), _day(t, 1)}


def facet_the_person_page_rewrites_only_the_edited_side_of_an_overnight_window(
    host_client, public_tournament
):
    for changed_day, expected in [
        (0, [(0, "09:00-10:00"), (1, "00:00-02:00")]),
        (1, [(0, "20:00-00:00"), (1, "09:00-10:00")]),
    ]:
        with facet(
            (
                changed_day,
                expected,
            )
        ):
            t = public_tournament
            person = PersonFactory(tournament=t, email="")
            _past_midnight(person, _day(t, 0))
            iso = _day(t, changed_day).isoformat()
            response = _person_page(
                host_client, t, person, **{f"from_{iso}": "09:00", f"to_{iso}": "10:00"}
            )
            assert response.status_code == 302
            assert _local(person) == [f"{_day(t, offset):%d} {hours}" for offset, hours in expected]


def facet_editing_the_tournament_edge_discards_the_outside_fragment(host_client, public_tournament):
    for at_start in [True, False]:
        with facet((at_start,)):
            t = public_tournament
            person = PersonFactory(tournament=t, email="")
            day = t.start_date if at_start else t.end_date
            overnight_start = day - datetime.timedelta(days=1) if at_start else day
            _past_midnight(person, overnight_start).full_clean()
            iso = day.isoformat()

            response = _person_page(
                host_client,
                t,
                person,
                available_days=[iso],
                **{f"from_{iso}": "09:00", f"to_{iso}": "10:00"},
            )

            assert response.status_code == 302
            assert _local(person) == [f"{day:%d} 09:00-10:00"]


def facet_a_rejoined_overnight_window_can_still_start_before_the_tournament(
    host_client, public_tournament
):
    t = public_tournament
    person = PersonFactory(tournament=t, email="")
    previous_day = t.start_date - datetime.timedelta(days=1)
    _past_midnight(person, previous_day)
    iso = t.start_date.isoformat()

    response = _person_page(
        host_client,
        t,
        person,
        available_days=[iso],
        **{f"from_{iso}": "00:00", f"to_{iso}": "03:00"},
    )

    assert response.status_code == 302
    assert _local(person) == [f"{previous_day:%d} 20:00-03:00"]


def facet_extending_overnight_hours_keeps_an_assigned_match_covered(host_client, assigned):
    for edits, start, end in [
        ([(1, "00:00", "03:00")], (0, "20:00"), (1, "03:00")),
        ([(0, "", ""), (1, "", "")], (0, "00:00"), (2, "00:00")),
    ]:
        with facet(
            (
                edits,
                start,
                end,
            )
        ):
            t, person, match = assigned.tournament, assigned.person, assigned.match
            t.day_starts_at = t.day_ends_at = None
            t.save(update_fields=["day_starts_at", "day_ends_at"])
            first_day = _day(t)
            tz = zoneinfo.ZoneInfo(t.timezone)
            person.availability.all().delete()
            _past_midnight(person, first_day)
            match.scheduled_start = datetime.datetime.combine(
                first_day, datetime.time(23, 50), tzinfo=tz
            )
            match.save(update_fields=["scheduled_start"])
            assert has_covering_availability(assigned.referee, match)

            edit = {}
            for offset, from_time, to_time in edits:
                iso = _day(t, offset).isoformat()
                edit.update({f"from_{iso}": from_time, f"to_{iso}": to_time})
            response = _person_page(host_client, t, person, **edit)

            assert response.status_code == 302
            row = person.availability.get()
            assert row.starts_at == datetime.datetime.combine(
                _day(t, start[0]), datetime.time.fromisoformat(start[1]), tzinfo=tz
            )
            assert row.ends_at == datetime.datetime.combine(
                _day(t, end[0]), datetime.time.fromisoformat(end[1]), tzinfo=tz
            )
            assert has_covering_availability(assigned.referee, match)


def facet_a_literal_2359_end_on_another_day_stays_2359(host_client, public_tournament):
    t = public_tournament
    person = PersonFactory(tournament=t, email="")
    overnight = _past_midnight(person, _day(t))
    day = _day(t, 2)
    iso = day.isoformat()

    response = _person_page(
        host_client,
        t,
        person,
        available_days=[_day(t).isoformat(), _day(t, 1).isoformat(), iso],
        **{f"from_{iso}": "19:00", f"to_{iso}": "23:59"},
    )

    assert response.status_code == 302
    assert _local(person) == [f"{_day(t):%d} 20:00-02:00", f"{day:%d} 19:00-23:59"]
    assert person.availability.filter(pk=overnight.pk).exists()


def facet_narrowing_a_whole_day_keeps_an_explicit_2359_end(host_client, public_tournament):
    t = public_tournament
    t.day_starts_at = t.day_ends_at = None
    t.save(update_fields=["day_starts_at", "day_ends_at"])
    person = PersonFactory(tournament=t, email="")
    day = _day(t)
    save_days(person, {day: None})
    assert day_picks(person) == {day: None}
    iso = day.isoformat()

    response = _person_page(
        host_client, t, person, **{f"from_{iso}": "19:00", f"to_{iso}": "23:59"}
    )

    assert response.status_code == 302
    assert _local(person) == [f"{day:%d} 19:00-23:59"]


def facet_an_overnight_edit_asks_before_leaving_a_match_uncovered(host_client, assigned):
    t, person, match = assigned.tournament, assigned.person, assigned.match
    second_day = _day(t, 1)
    tz = zoneinfo.ZoneInfo(t.timezone)
    person.availability.all().delete()
    overnight = _past_midnight(person, _day(t, 0))
    overnight.ends_at = datetime.datetime.combine(second_day, datetime.time(12), tzinfo=tz)
    overnight.save(update_fields=["ends_at"])
    match.scheduled_start = datetime.datetime.combine(second_day, datetime.time(10), tzinfo=tz)
    match.save(update_fields=["scheduled_start"])

    iso = second_day.isoformat()
    edit = {f"from_{iso}": "08:00", f"to_{iso}": "09:00"}
    response = _person_page(host_client, t, person, **edit)
    assert response.status_code == 400
    assert match.code in str(response.context["form"].errors["confirm_availability"])
    assert _local(person) == [f"{_day(t, 0):%d} 20:00-12:00"]


def facet_an_approved_referee_joining_through_an_approve_at_once_link_is_told_what_was_kept(
    client, assigned
):
    from django.contrib.messages import get_messages

    from core.models import JoinLink
    from core.tests.factories import RoleFactory

    t = assigned.tournament
    role = RoleFactory(tournament=t, name="Judge", sport="rescue")
    link = JoinLink.create_for(t, auto_approve=True, roles=[role])
    assert link.approves_at_once and not link.enlists_referee
    client.force_login(assigned.user)
    iso = _day(t, 0).isoformat()
    response = client.post(
        reverse("core:join_code", args=[link.code]),
        {
            "first_name": "A",
            "last_name": "B",
            **TICK,
            "available_days": [iso],
            f"from_{iso}": "12:00",
            f"to_{iso}": "14:00",  # the 10:00 match is not inside it
        },
    )
    assert response.status_code == 302
    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert any("left as they were" in text and assigned.match.code in text for text in texts)
    assert day_picks(assigned.person)[_day(t, 0)] is None  # still the whole day


@pytest.mark.sweep
def test_days_are_stored_per_day_and_rewritten_only_where_asked():
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_whole_day_is_the_tournament_hours_widened_by_the_leagues,
        facet_a_whole_day_without_any_hours_is_the_whole_calendar_day,
        facet_whole_days_and_from_to_times_are_stored_per_day,
        facet_saving_again_keeps_what_is_the_same_and_replaces_the_rest,
        facet_only_the_asked_days_are_rewritten,
        facet_a_window_must_touch_the_tournament,
        facet_an_approved_person_applying_again_changes_only_the_days_that_differ,
    )


def test_the_application_and_the_person_page_take_days_and_times(
    client, volunteer, public_tournament, host_client, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_ticked_day_without_times_is_the_whole_day,
        facet_a_ticked_day_with_times_is_that_window,
        facet_times_of_a_day_that_is_not_ticked_are_ignored,
        facet_a_ticked_day_needs_both_times_in_order_or_none,
        facet_a_time_in_the_hour_the_clocks_skip_is_refused,
        facet_times_around_the_skipped_hour_save,
        facet_the_person_page_edits_availability_and_keeps_untouched_days,
    )


def test_overnight_windows_and_the_referee_reading_the_hours(
    public_tournament, host_client, client, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_referee_can_be_assigned_only_inside_their_persons_availability,
        facet_giving_the_referee_role_never_copies_hours,
        facet_re_applying_a_different_pick_on_an_existing_day_replaces_it,
        facet_a_day_with_a_window_past_midnight_is_left_alone,
        facet_a_window_past_midnight_shows_on_both_days_it_touches,
        facet_the_person_page_rewrites_only_the_edited_side_of_an_overnight_window,
        facet_editing_the_tournament_edge_discards_the_outside_fragment,
        facet_a_rejoined_overnight_window_can_still_start_before_the_tournament,
        facet_a_literal_2359_end_on_another_day_stays_2359,
        facet_narrowing_a_whole_day_keeps_an_explicit_2359_end,
    )


def test_hours_under_an_assigned_match_ask_first(assigned, host_client, client_for, client, host):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_re_applying_keeps_a_day_that_would_leave_an_assigned_match_uncovered,
        facet_the_person_page_asks_before_taking_hours_from_under_an_assigned_match,
        facet_another_sports_committee_cannot_take_hours_from_a_referees_assigned_match,
        facet_the_person_page_does_not_ask_when_the_match_stays_covered,
        facet_extending_overnight_hours_keeps_an_assigned_match_covered,
        facet_an_overnight_edit_asks_before_leaving_a_match_uncovered,
        facet_an_approved_referee_joining_through_an_approve_at_once_link_is_told_what_was_kept,
    )
