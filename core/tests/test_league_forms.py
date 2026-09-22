"""LeagueForm."""

import pytest

from core.forms.tournament import LeagueForm
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def test_scoring_overrides_are_optional():
    form = LeagueForm()
    assert list(form.fields) == [
        "name",
        "abbrev",
        "points_win",
        "points_draw",
        "points_loss",
        "bye_home_goals",
    ]
    assert not form.fields["points_win"].required
    assert not form.fields["bye_home_goals"].required


def test_abbrev_is_uppercased_including_on_rename():
    assert LeagueForm(data={"name": "Infrared", "abbrev": "ir"}).is_valid()
    form = LeagueForm(instance=LeagueFactory(abbrev="OLD"), data={"name": "New", "abbrev": "new"})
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
    form = LeagueForm(data=data)
    assert not form.is_valid()
    assert field in form.errors
