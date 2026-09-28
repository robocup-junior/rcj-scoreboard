"""Referee.user link: nullability, SET_NULL, one-account-per-tournament."""

import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import UserFactory
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def test_reverse_accessor_lists_referee_records_across_tournaments():
    user = UserFactory()
    records = {RefereeFactory(user=user).pk, RefereeFactory(user=user).pk}
    assert set(user.referee_records.values_list("pk", flat=True)) == records


def test_deleting_user_nulls_the_link_not_the_referee():
    user = UserFactory()
    ref = RefereeFactory(user=user)
    user.delete()
    ref.refresh_from_db()
    assert ref.user_id is None


def test_one_account_per_tournament_but_many_unlinked(tournament):
    user = UserFactory()
    RefereeFactory(tournament=tournament, user=user)
    RefereeFactory(tournament=tournament)
    RefereeFactory(tournament=tournament)
    assert Referee.objects.filter(tournament=tournament, user__isnull=True).count() == 2
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tournament, user=user)
