from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from core.forms.referee import RefereeCardForm
from core.people.service import link_people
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


def _wants(referee):
    return dict(referee.league_eligibilities.values_list("league__abbrev", "wants"))


def test_the_card_form_scopes_syncs_and_validates(tour, referee):
    in_league = LeagueFactory(tournament=tour, abbrev="IR")
    other = LeagueFactory()
    form = RefereeCardForm(data=_data(), tournament=tour, instance=referee)
    pks = set(form.fields["leagues"].queryset.values_list("pk", flat=True))
    assert in_league.pk in pks
    assert other.pk not in pks
    assert form.is_valid(), form.errors
    assert form.save().tournament_id == tour.pk

    # The eligibility is added, removed and idempotent.
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    both = RefereeFactory(tournament=tour)
    RefereeLeagueEligibilityFactory(referee=both, league=in_league)
    RefereeLeagueEligibilityFactory(referee=both, league=vis)
    assert list(RefereeCardForm(instance=both, tournament=tour).fields["leagues"].initial) in (
        [in_league.pk, vis.pk],
        [vis.pk, in_league.pk],
    )
    form = RefereeCardForm(
        data=_data(leagues=[in_league.pk, ev3.pk]), instance=both, tournament=tour
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(both)
    form.sync_eligibility(both)
    assert _eligible(both) == {in_league.pk, ev3.pk}
    assert both.league_eligibilities.count() == 2

    # R32: "can referee" versus "wants to referee", per league.
    wanting = RefereeFactory(tournament=tour)
    form = RefereeCardForm(
        data=_data(leagues=[in_league.pk, vis.pk], wanted_leagues=[vis.pk, ev3.pk]),
        instance=wanting,
        tournament=tour,
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(wanting)
    # Wanting EV3 also makes them able to referee it.
    assert _wants(wanting) == {"IR": False, "VIS": True, "EV3": True}
    # Editing changes wants without recreating rows.
    old = RefereeFactory(tournament=tour)
    row = RefereeLeagueEligibilityFactory(referee=old, league=in_league)  # a pre-split row: both
    assert row.wants is True
    form = RefereeCardForm(data=_data(leagues=[in_league.pk]), instance=old, tournament=tour)
    assert form.is_valid(), form.errors
    form.sync_eligibility(old)
    row.refresh_from_db()
    assert row.wants is False
    # The form prefills the wanted leagues from the wants flag.
    prefilled = RefereeFactory(tournament=tour)
    RefereeLeagueEligibilityFactory(referee=prefilled, league=in_league, wants=True)
    RefereeLeagueEligibilityFactory(referee=prefilled, league=vis, wants=False)
    form = RefereeCardForm(instance=prefilled, tournament=tour)
    assert list(form.fields["wanted_leagues"].initial) == [in_league.pk]
    assert set(form.fields["leagues"].initial) == {in_league.pk, vis.pk}

    # RF-01: availability is painted on the referee calendar, not typed here.
    for form in (
        RefereeCardForm(tournament=tour, instance=referee),
        RefereeCardForm(tournament=tour, instance=referee, data=_data()),
    ):
        assert not {f for f in form.fields if "availab" in f}
    assert "position" not in form.fields
    assert "or more counts as experienced" in form.fields["experience_level"].help_text
    assert form.is_valid(), form.errors
    assert not form.save().person.availability.exists()

    # Experience level (#382): decimals from 0 to 5, and past events, both optional.
    for value in ("0", "2.5", "5.0"):
        form = RefereeCardForm(
            data=_data(experience_level=value), tournament=tour, instance=referee
        )
        assert form.is_valid(), (value, form.errors)
    for value in ("5.1", "-1", "2.55", "abc"):
        form = RefereeCardForm(
            data=_data(experience_level=value), tournament=tour, instance=referee
        )
        assert not form.is_valid() and "experience_level" in form.errors, value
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
    negative = RefereeCardForm(data=_data(past_events="-1"), tournament=tour, instance=referee)
    assert not negative.is_valid()
    for level, experienced in (("3.0", True), ("2.9", False), (None, False)):
        built = RefereeFactory.build(experience_level=None if level is None else Decimal(level))
        assert built.is_experienced is experienced, level


@pytest.mark.sweep
def test_a_login_email_links_one_person_of_a_tournament(tour):
    user = UserFactory(email="ref@example.com")
    first = RefereeFactory(tournament=tour, person__user=user)
    second = RefereeFactory(tournament=tour, person__email="REF@example.com")
    assert link_people(user) == []
    second.person.refresh_from_db()
    assert second.person.user_id is None
    first.person.refresh_from_db()
    assert first.person.user_id == user.pk

    # The database refuses a duplicate login email in a tournament, but not a blank one.
    RefereeFactory(tournament=tour, person__email="dup@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tour, person__email="DUP@example.com")
    RefereeFactory(tournament=tour, person__email="")
    RefereeFactory(tournament=tour, person__email="")
