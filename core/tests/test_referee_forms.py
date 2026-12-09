import datetime
import zoneinfo
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from core.forms.referee import RefereeCardForm
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**overrides):
    """What the card posts: its fields under the ``referee`` prefix."""
    fields = {"active": True, **overrides}
    return {f"referee-{name}": value for name, value in fields.items()}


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
    form = RefereeCardForm(data=_data(), tournament=tour, instance=referee)
    pks = set(form.fields["leagues"].queryset.values_list("pk", flat=True))
    assert in_league.pk in pks
    assert other.pk not in pks
    assert form.is_valid(), form.errors
    assert form.save().tournament_id == tour.pk


def test_sync_eligibility_adds_removes_and_is_idempotent(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    assert list(RefereeCardForm(instance=referee, tournament=tour).fields["leagues"].initial) in (
        [ir.pk, vis.pk],
        [vis.pk, ir.pk],
    )
    form = RefereeCardForm(data=_data(leagues=[ir.pk, ev3.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    form.sync_eligibility(referee)
    assert _eligible(referee) == {ir.pk, ev3.pk}
    assert referee.league_eligibilities.count() == 2


def test_login_does_not_link_a_second_person_of_the_same_tournament(tour):
    from core.people.service import link_people

    user = UserFactory(email="ref@example.com")
    first = RefereeFactory(tournament=tour, person__user=user)
    second = RefereeFactory(tournament=tour, person__email="REF@example.com")
    assert link_people(user) == []
    second.person.refresh_from_db()
    assert second.person.user_id is None
    first.person.refresh_from_db()
    assert first.person.user_id == user.pk


def test_db_rejects_duplicate_login_email_in_a_tournament(tour):
    from django.db import IntegrityError, transaction

    RefereeFactory(tournament=tour, person__email="ref@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tour, person__email="REF@example.com")
    RefereeFactory(tournament=tour, person__email="")
    RefereeFactory(tournament=tour, person__email="")


def test_the_referee_card_asks_for_no_time(tour, referee):
    """RF-01: availability is painted on the referee calendar, not typed here."""
    for form in (
        RefereeCardForm(tournament=tour, instance=referee),
        RefereeCardForm(tournament=tour, instance=referee, data=_data()),
    ):
        assert not {f for f in form.fields if "availab" in f}
    assert "position" not in form.fields
    assert "or more counts as experienced" in form.fields["experience_level"].help_text
    assert form.is_valid(), form.errors
    assert not form.save().person.availability.exists()


# --- experience level and past events (#382) ------------------------------------------------


@pytest.mark.parametrize("value", ["0", "2.5", "5.0"])
def test_experience_level_accepts_decimals_from_0_to_5(tour, referee, value):
    form = RefereeCardForm(data=_data(experience_level=value), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors


@pytest.mark.parametrize("value", ["5.1", "-1", "2.55", "abc"])
def test_experience_level_rejects_values_outside_the_scale(tour, referee, value):
    form = RefereeCardForm(data=_data(experience_level=value), tournament=tour, instance=referee)
    assert not form.is_valid()
    assert "experience_level" in form.errors


def test_experience_and_past_events_are_saved_and_optional(tour, referee):
    form = RefereeCardForm(
        data=_data(experience_level="2.5", past_events="4"), tournament=tour, instance=referee
    )
    assert form.is_valid(), form.errors
    saved = form.save()
    saved.refresh_from_db()
    assert (saved.experience_level, saved.past_events) == (Decimal("2.5"), 4)
    blank = RefereeCardForm(data=_data(), tournament=tour, instance=referee)
    assert blank.is_valid(), blank.errors
    assert blank.save().experience_level is None


def test_negative_past_events_are_rejected(tour, referee):
    form = RefereeCardForm(data=_data(past_events="-1"), tournament=tour, instance=referee)
    assert not form.is_valid()


@pytest.mark.parametrize(("level", "experienced"), [("3.0", True), ("2.9", False), (None, False)])
def test_three_or_more_counts_as_experienced(level, experienced):
    referee = RefereeFactory.build(experience_level=None if level is None else Decimal(level))
    assert referee.is_experienced is experienced


# --- R32: "can referee" versus "wants to referee" ---------------------------------------------


def _wants(referee):
    return dict(referee.league_eligibilities.values_list("league__abbrev", "wants"))


def test_the_form_saves_can_and_want_per_league(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    form = RefereeCardForm(
        data=_data(leagues=[ir.pk, vis.pk], wanted_leagues=[vis.pk, ev3.pk]),
        instance=referee,
        tournament=tour,
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    # Wanting EV3 also makes them able to referee it.
    assert _wants(referee) == {"IR": False, "VIS": True, "EV3": True}


def test_editing_changes_wants_without_recreating_rows(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    row = RefereeLeagueEligibilityFactory(referee=referee, league=ir)  # a pre-split row: both
    assert row.wants is True
    form = RefereeCardForm(data=_data(leagues=[ir.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.sync_eligibility(referee)
    row.refresh_from_db()
    assert row.wants is False


def test_the_form_prefills_wanted_leagues_from_the_wants_flag(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir, wants=True)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis, wants=False)
    form = RefereeCardForm(instance=referee, tournament=tour)
    assert list(form.fields["wanted_leagues"].initial) == [ir.pk]
    assert set(form.fields["leagues"].initial) == {ir.pk, vis.pk}
