"""core.League and core.Stage: normalisation, scoped uniqueness, ordering and cascades."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import League, Stage
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_league_abbrev_is_normalised_and_leagues_are_unique_per_tournament(tournament):
    elsewhere = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="ir", name="Infrared", order=1)
    league.refresh_from_db()
    assert league.abbrev == "IR"
    for abbrev in ("I-R", "ir"):  # full_clean runs before save() uppercases
        with pytest.raises(ValidationError):
            LeagueFactory.build(abbrev=abbrev).full_clean()

    # Another tournament is fine; the same abbrev, name or order in one tournament is not.
    for field, value in (("abbrev", "IR"), ("name", "Infrared"), ("order", 1)):
        LeagueFactory(tournament=elsewhere, **{field: value})
        with pytest.raises(IntegrityError), transaction.atomic():
            LeagueFactory(tournament=tournament, **{field: value})
    # The abbrev is unique whatever its case, in the database too.
    sibling = LeagueFactory(tournament=tournament, abbrev="OTHER")
    with pytest.raises(IntegrityError), transaction.atomic():
        League.objects.filter(pk=sibling.pk).update(abbrev="ir")


def test_stage_order_is_unique_per_league_and_its_status_is_checked():
    stage = StageFactory(order=1)
    StageFactory(order=1)  # another league is fine
    with pytest.raises(IntegrityError), transaction.atomic():
        StageFactory(league=stage.league, order=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        Stage.objects.filter(pk=stage.pk).update(status="garbage")
