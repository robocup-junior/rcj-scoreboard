import datetime
import zoneinfo

import pytest
from django.contrib.auth import get_user_model

from core.forms.referee import RefereeAvailabilityForm, RefereeForm
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import RefereeAvailability
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**overrides):
    return {"active": True, **overrides}


def _eligible(referee):
    return set(referee.league_eligibilities.values_list("league_id", flat=True))


@pytest.fixture
def tour():
    return TournamentFactory(timezone="Europe/Bratislava")


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour)


def _local(tour, day, hour, minute=0):
    return datetime.datetime.combine(
        day, datetime.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )


def test_referee_form_scopes_leagues_to_the_tournament(tour, referee):
    in_league = LeagueFactory(tournament=tour, abbrev="IR")
    other = LeagueFactory()
    form = RefereeForm(data=_data(), instance=referee, tournament=tour)
    pks = set(form.fields["leagues"].queryset.values_list("pk", flat=True))
    assert in_league.pk in pks
    assert other.pk not in pks
    assert form.is_valid(), form.errors


def test_sync_eligibility_adds_removes_and_is_idempotent(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    assert list(RefereeForm(instance=referee, tournament=tour).fields["leagues"].initial) in (
        [ir.pk, vis.pk],
        [vis.pk, ir.pk],
    )
    form = RefereeForm(data=_data(leagues=[ir.pk, ev3.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    form.sync_eligibility(referee)
    assert _eligible(referee) == {ir.pk, ev3.pk}
    assert referee.league_eligibilities.count() == 2


def test_form_edits_only_roster_details_not_the_name(tour, referee):
    original = (referee.first_name, referee.last_name)
    form = RefereeForm(
        data={
            "first_name": "Ada",
            "last_name": "Lovelace",
            "active": "",
            "position": "2",
            "notes": "Prefers mornings",
        },
        instance=referee,
        tournament=tour,
    )
    assert form.is_valid(), form.errors
    saved = form.save()
    saved.refresh_from_db()
    assert (saved.first_name, saved.last_name) == original
    assert (saved.active, saved.position, saved.notes) == (False, 2, "Prefers mornings")


def test_availability_form_combines_into_aware_instants(tour, referee):
    form = RefereeAvailabilityForm(
        data={"date": tour.start_date.isoformat(), "starts_at": "09:00", "ends_at": "12:00"},
        referee=referee,
    )
    assert form.is_valid(), form.errors
    window = form.save()
    assert window.starts_at == _local(tour, tour.start_date, 9)
    assert window.starts_at.utcoffset() == _local(tour, tour.start_date, 9).utcoffset()


@pytest.mark.parametrize(
    "day_offset, starts_at, ends_at, error",
    [
        (None, "12:00", "12:00", "ends_at"),
        (None, "12:00", "11:00", "ends_at"),
        (5, "09:00", "12:00", "date range"),
    ],
)
def test_availability_form_rejects(tour, referee, day_offset, starts_at, ends_at, error):
    day = (
        tour.start_date
        if day_offset is None
        else tour.end_date + datetime.timedelta(days=day_offset)
    )
    form = RefereeAvailabilityForm(
        data={"date": day.isoformat(), "starts_at": starts_at, "ends_at": ends_at},
        referee=referee,
    )
    assert not form.is_valid()
    if error == "ends_at":
        assert "ends_at" in form.errors
    else:
        assert any(error in " ".join(errs) for errs in form.errors.values())


def test_availability_form_edit_populates_local_fields(tour, referee):
    window = RefereeAvailability.objects.create(
        referee=referee,
        starts_at=_local(tour, tour.start_date, 8),
        ends_at=_local(tour, tour.start_date, 10, 30),
    )
    form = RefereeAvailabilityForm(instance=window, referee=referee)
    assert form.initial["date"] == tour.start_date
    assert form.initial["starts_at"] == datetime.time(8, 0)
    assert form.initial["ends_at"] == datetime.time(10, 30)


def test_availability_form_overnight_window_round_trips(tour, referee):
    next_day = tour.start_date + datetime.timedelta(days=1)
    if next_day > tour.end_date:
        pytest.skip("tournament too short for a multi-day window")
    form = RefereeAvailabilityForm(
        data={
            "date": tour.start_date.isoformat(),
            "starts_at": "22:00",
            "end_date": next_day.isoformat(),
            "ends_at": "02:00",
        },
        referee=referee,
    )
    assert form.is_valid(), form.errors
    window = form.save()
    assert window.ends_at == _local(tour, next_day, 2)
    edit = RefereeAvailabilityForm(instance=window, referee=referee)
    assert edit.initial["date"] == tour.start_date
    assert edit.initial["end_date"] == next_day
    assert edit.initial["ends_at"] == datetime.time(2, 0)
