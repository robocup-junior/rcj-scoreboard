"""core.League and core.Stage: normalisation, scoped uniqueness, ordering and cascades."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import League, Stage
from core.tests.factories import LeagueFactory, StageFactory

pytestmark = pytest.mark.django_db


def test_league_abbrev_is_uppercased_on_save():
    league = LeagueFactory(abbrev="ir")
    league.refresh_from_db()
    assert league.abbrev == "IR"


@pytest.mark.parametrize("abbrev", ["I-R", "ir"])  # full_clean runs before save() uppercases
def test_league_abbrev_validator_rejects(abbrev):
    with pytest.raises(ValidationError):
        LeagueFactory.build(abbrev=abbrev).full_clean()


@pytest.mark.parametrize(("field", "value"), [("abbrev", "IR"), ("name", "Infrared"), ("order", 1)])
def test_league_fields_are_unique_per_tournament(field, value):
    league = LeagueFactory(**{field: value})
    LeagueFactory(**{field: value})  # another tournament is fine
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, **{field: value})


def test_league_abbrev_uniqueness_is_case_insensitive_in_the_db():
    league = LeagueFactory(abbrev="IR")
    sibling = LeagueFactory(tournament=league.tournament, abbrev="OTHER")
    with pytest.raises(IntegrityError):
        League.objects.filter(pk=sibling.pk).update(abbrev="ir")


def test_stage_order_is_unique_per_league():
    stage = StageFactory(order=1)
    StageFactory(order=1)  # another league is fine
    with pytest.raises(IntegrityError):
        StageFactory(league=stage.league, order=1)


def test_stage_status_check_constraint():
    stage = StageFactory()
    with pytest.raises(IntegrityError):
        Stage.objects.filter(pk=stage.pk).update(status="garbage")
