import pytest

from core.tests.factories import StageFactory, TeamFactory
from soccer.models import Match


@pytest.mark.django_db
def test_match_external_ref_defaults_to_empty_dict():
    stage = StageFactory(stage_type="round_robin")
    home = TeamFactory(league=stage.league)
    away = TeamFactory(league=stage.league)
    m = Match(stage=stage, sequence=1, home_team=home, away_team=away, status="scheduled")
    m.save()
    m.refresh_from_db()
    assert m.external_ref == {}


@pytest.mark.django_db
def test_match_external_ref_round_trips():
    stage = StageFactory(stage_type="round_robin")
    home = TeamFactory(league=stage.league)
    away = TeamFactory(league=stage.league)
    m = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        away_team=away,
        status="scheduled",
        external_ref={"catigoal": {"number": 7}},
    )
    m.save()
    m.refresh_from_db()
    assert m.external_ref["catigoal"]["number"] == 7
