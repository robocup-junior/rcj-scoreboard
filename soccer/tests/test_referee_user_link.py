"""Referee.user link: nullability, SET_NULL, one-account-per-tournament."""

import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import TournamentFactory, UserFactory
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def test_user_defaults_to_null():
    ref = RefereeFactory()
    assert ref.user_id is None


def test_reverse_accessor_lists_referee_records():
    user = UserFactory()
    r1 = RefereeFactory(user=user)
    r2 = RefereeFactory(user=user)  # different tournament (factory makes its own)
    assert set(user.referee_records.values_list("pk", flat=True)) == {r1.pk, r2.pk}


def test_deleting_user_nulls_the_link_not_the_referee():
    user = UserFactory()
    ref = RefereeFactory(user=user)
    user.delete()
    ref.refresh_from_db()
    assert ref.user_id is None
    assert Referee.objects.filter(pk=ref.pk).exists()


def test_one_account_per_tournament_enforced():
    tournament = TournamentFactory()
    user = UserFactory()
    RefereeFactory(tournament=tournament, user=user)
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tournament, user=user)


def test_many_null_users_allowed_in_one_tournament():
    tournament = TournamentFactory()
    RefereeFactory(tournament=tournament, user=None)
    RefereeFactory(tournament=tournament, user=None)  # must not raise
    assert Referee.objects.filter(tournament=tournament, user__isnull=True).count() == 2
