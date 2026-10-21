import datetime

import pytest
from django.contrib.auth import get_user_model

from core.forms.referee import RefereeAvailabilityForm, RefereeForm
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**overrides):
    return {"first_name": "Ada", "last_name": "Lovelace", "active": True, **overrides}


def _eligible(referee):
    return set(referee.league_eligibilities.values_list("league_id", flat=True))


@pytest.fixture
def tour():
    return TournamentFactory(timezone="Europe/Bratislava")


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour)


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


def test_new_email_creates_normalized_passwordless_user(tour):
    form = RefereeForm(data=_data(email="Ref@Example.com"), tournament=tour)
    assert form.is_valid(), form.errors
    user = form.save().user
    assert user.email == "ref@example.com"
    assert not user.has_usable_password()


def test_edit_prefills_email_and_clearing_it_unlinks():
    ref = RefereeFactory(user=UserFactory(email="ref@example.com"))
    assert RefereeForm(tournament=ref.tournament, instance=ref).fields["email"].initial == (
        "ref@example.com"
    )
    form = RefereeForm(data=_data(email=""), tournament=ref.tournament, instance=ref)
    assert form.is_valid(), form.errors
    assert form.save().user_id is None


def test_email_already_linked_in_same_tournament_is_rejected(tour):
    RefereeFactory(tournament=tour, user=UserFactory(email="ref@example.com"))
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour)
    assert not form.is_valid()
    assert "email" in form.errors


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
