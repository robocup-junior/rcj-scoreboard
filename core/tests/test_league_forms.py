"""LeagueForm."""

import pytest

from core.forms.tournament import LeagueForm
from core.models import League
from core.tests.factories import LeagueFactory
from rescue.models import RescueLeagueConfig

pytestmark = pytest.mark.django_db

SCORING = ("points_win", "points_draw", "points_loss", "bye_home_goals")


def _soccer(**overrides):
    return {
        "name": "Infrared",
        "abbrev": "IR",
        "league_type": League.Type.SOCCER,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
        **overrides,
    }


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"name": "X", "abbrev": "E1-SK"}, "abbrev"),
    ],
)
def test_invalid(data, field):
    form = LeagueForm(data=_soccer(**data))
    assert not form.is_valid()
    assert field in form.errors


def test_soccer_league_requires_every_scoring_field():
    form = LeagueForm(data={"name": "Infrared", "abbrev": "IR", "league_type": "soccer"})
    assert not form.is_valid()
    assert set(SCORING) <= form.errors.keys()


def test_rescue_league_requires_a_subleague():
    form = LeagueForm(data={"name": "Rescue", "abbrev": "RS", "league_type": "rescue"})
    assert "rescue_subleague" in form.errors


@pytest.mark.parametrize("league_type", [League.Type.RESCUE, League.Type.ONSTAGE])
@pytest.mark.parametrize("points", [{}, {"points_win": 9, "points_draw": 4, "points_loss": 2}])
def test_non_soccer_league_clears_soccer_points(league_type, points):
    data = {"name": "Non Soccer", "abbrev": "NS", "league_type": league_type, **points}
    if league_type == League.Type.RESCUE:
        data["rescue_subleague"] = RescueLeagueConfig.Subleague.LINE
    form = LeagueForm(data=data)
    assert form.is_valid(), form.errors
    assert [form.cleaned_data[f] for f in SCORING[:3]] == [None, None, None]


def test_edit_ignores_a_submitted_league_type_change():
    league = LeagueFactory()
    form = LeagueForm(
        instance=league,
        data=_soccer(name=league.name, abbrev=league.abbrev, league_type=League.Type.RESCUE),
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["league_type"] == League.Type.SOCCER
    assert [form.cleaned_data[f] for f in SCORING[:3]] == [3, 1, 0]
