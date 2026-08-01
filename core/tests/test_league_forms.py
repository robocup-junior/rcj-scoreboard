"""Tests for LeagueForm."""

import pytest

from core.forms import LeagueForm
from core.models import League
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def _soccer_data(**overrides):
    data = {
        "name": "Infrared",
        "abbrev": "IR",
        "league_type": League.Type.SOCCER,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }
    data.update(overrides)
    return data


def test_form_fields_put_league_type_before_soccer_scoring():
    form = LeagueForm()
    assert list(form.fields.keys()) == [
        "name",
        "abbrev",
        "league_type",
        "points_win",
        "points_draw",
        "points_loss",
        "bye_home_goals",
        "rescue_subleague",
    ]
    assert list(form.fields).index("league_type") < list(form.fields).index("points_win")
    assert not form.fields["points_win"].required
    assert not form.fields["bye_home_goals"].required


def test_form_uppercases_lowercase_abbrev():
    form = LeagueForm(data=_soccer_data(abbrev="ir"))
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "IR"


def test_form_rejects_abbrev_with_hyphen():
    form = LeagueForm(data=_soccer_data(name="X", abbrev="E1-SK"))
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_form_rejects_empty_abbrev():
    form = LeagueForm(data=_soccer_data(name="X", abbrev=""))
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_form_rejects_empty_name():
    form = LeagueForm(data=_soccer_data(name="", abbrev="IR"))
    assert not form.is_valid()
    assert "name" in form.errors


def test_form_lets_caller_rename_abbrev_on_existing_instance():
    """Edit flow: same form class with `instance=...` supports rename."""
    league = LeagueFactory(name="Old", abbrev="OLD")
    form = LeagueForm(
        instance=league,
        data=_soccer_data(name="New Name", abbrev="NEW"),
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "NEW"


def test_form_requires_soccer_scoring_fields_for_soccer_leagues():
    form = LeagueForm(
        data={
            "name": "Infrared",
            "abbrev": "IR",
            "league_type": League.Type.SOCCER,
        }
    )
    assert not form.is_valid()
    for field_name in ("points_win", "points_draw", "points_loss", "bye_home_goals"):
        assert field_name in form.errors


@pytest.mark.parametrize("league_type", [League.Type.RESCUE, League.Type.ONSTAGE])
def test_form_non_soccer_leagues_allow_blank_scoring_and_clear_points(league_type):
    data = {
        "name": "Non Soccer",
        "abbrev": "NS",
        "league_type": league_type,
    }
    if league_type == League.Type.RESCUE:
        data["rescue_subleague"] = League.RescueSubleague.LINE
    form = LeagueForm(data=data)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["points_win"] is None
    assert form.cleaned_data["points_draw"] is None
    assert form.cleaned_data["points_loss"] is None


@pytest.mark.parametrize("league_type", [League.Type.RESCUE, League.Type.ONSTAGE])
def test_form_non_soccer_leagues_discard_posted_soccer_points(league_type):
    data = {
        "name": "Non Soccer",
        "abbrev": "NS",
        "league_type": league_type,
        "points_win": 9,
        "points_draw": 4,
        "points_loss": 2,
        "bye_home_goals": 7,
    }
    if league_type == League.Type.RESCUE:
        data["rescue_subleague"] = League.RescueSubleague.LINE
    form = LeagueForm(data=data)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["points_win"] is None
    assert form.cleaned_data["points_draw"] is None
    assert form.cleaned_data["points_loss"] is None
