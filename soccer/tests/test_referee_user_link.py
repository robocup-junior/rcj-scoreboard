"""Referee.user link: nullability, SET_NULL, one-account-per-tournament."""

import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import UserFactory
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def test_one_account_per_tournament_but_many_unlinked(tournament):
    user = UserFactory()
    RefereeFactory(tournament=tournament, user=user)
    RefereeFactory(tournament=tournament)
    RefereeFactory(tournament=tournament)
    assert Referee.objects.filter(tournament=tournament, user__isnull=True).count() == 2
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tournament, user=user)
