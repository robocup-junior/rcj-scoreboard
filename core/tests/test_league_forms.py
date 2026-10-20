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


def test_league_type_precedes_the_optional_scoring_fields():
    form = LeagueForm()
    assert list(form.fields) == [
        "name",
        "abbrev",
        "league_type",
        *SCORING,
        "rescue_subleague",
    ]
    assert not form.fields["points_win"].required
    assert not form.fields["bye_home_goals"].required


def test_abbrev_is_uppercased_including_on_rename():
    assert LeagueForm(data=_soccer(abbrev="ir")).is_valid()
    form = LeagueForm(instance=LeagueFactory(abbrev="OLD"), data=_soccer(name="New", abbrev="new"))
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "NEW"


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"name": "X", "abbrev": "E1-SK"}, "abbrev"),
        ({"name": "X", "abbrev": ""}, "abbrev"),
        ({"name": "", "abbrev": "IR"}, "name"),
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


def test_edit_form_fixes_league_type_and_omits_subleague():
    form = LeagueForm(instance=LeagueFactory())
    assert form.fields["league_type"].disabled
    assert "rescue_subleague" not in form.fields


def test_edit_ignores_a_submitted_league_type_change():
    league = LeagueFactory()
    form = LeagueForm(
        instance=league,
        data=_soccer(name=league.name, abbrev=league.abbrev, league_type=League.Type.RESCUE),
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["league_type"] == League.Type.SOCCER
    assert [form.cleaned_data[f] for f in SCORING[:3]] == [3, 1, 0]


def test_scoring_fields_use_short_labels_and_no_soccer_only_hints():
    form = LeagueForm()
    assert [form.fields[f].label for f in SCORING[:3]] == [
        "Win points",
        "Draw points",
        "Loss points",
    ]
    assert not any(form.fields[f].help_text for f in SCORING[:3])
    bye = form.fields["bye_home_goals"]
    assert (bye.label, bye.help_text) == (
        "Goals awarded for a bye",
        "Credited to the team that gets a bye.",
    )


def test_edit_form_league_type_hint_says_it_is_fixed():
    hint = LeagueForm(instance=LeagueFactory()).fields["league_type"].help_text
    assert hint == "Fixed when the league was created."
