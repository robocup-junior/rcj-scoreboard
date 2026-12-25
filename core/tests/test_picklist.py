"""The pick list (core.web.widgets.PickList, static/js/picklist.js): markup and POST round-trip.

The script itself is not unit-tested; these tests cover the markup it works on and the form shapes.
"""

import re

import pytest
from django import forms
from django.http import QueryDict

from core.models import Team
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from core.web.widgets import PickGroup, PickList, PickOne

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour():
    return TournamentFactory()


@pytest.mark.sweep
def test_value_mode_groups_are_values_and_cover_their_rows():
    choices = [(PickGroup("Soccer Entry (SE)", "league:7"), [(1, "Kickbots")])]
    html = str(PickList(choices=choices, group="value").render("who", ["league:7"]))
    assert 'name="who" value="league:7"' in html and "via Soccer Entry (SE)" in html
    assert 'data-group="value"' in html
    all_mode = str(PickList(choices=choices).render("who", []))
    assert 'value="league:7"' not in all_mode


def test_post_round_trip_keeps_the_plain_shape():
    class F(forms.Form):
        teams = forms.MultipleChoiceField(
            choices=[(PickGroup("A"), [("1", "x"), ("2", "y")]), (PickGroup("B"), [("3", "z")])],
            widget=PickList,
        )

    form = F(QueryDict("teams=1&teams=3"))
    assert form.is_valid() and form.cleaned_data["teams"] == ["1", "3"]
    assert 'value="1"' in str(F(QueryDict("teams=1"))["teams"]) and "checked" in str(
        F(QueryDict("teams=1"))["teams"]
    )


def _team_form(*, required):
    class F(forms.Form):
        team = forms.ModelChoiceField(
            Team.objects.order_by("name"),
            required=required,
            blank=not required,  # Django drops empty_label for a radio widget otherwise
            empty_label="None",
            widget=PickOne(group_by=lambda t: t.league.name),
        )

    return F


def _checked_in(html):
    return re.findall(r'value="([^"]*)"[^>]*checked', html)


@pytest.mark.sweep
def test_a_single_list_with_a_placeholder_choice_starts_with_nothing_ticked():
    from django.template import Context, Template

    class F(forms.Form):
        region = forms.ChoiceField(
            choices=[("", "Choose a region"), ("de", "Germany")],
            widget=PickOne("Region"),
        )

    form = F()
    html = str(form["region"])
    assert _checked_in(html) == [] and not form.is_valid()  # a select showed the placeholder
    assert "region" in F({}).errors  # nothing posted: required
    assert _checked_in(str(F({})["region"])) == []  # and the re-render guesses nothing
    tag = Template('{% load picklist_tags %}{% picklist "q" pairs single=True label="Q" %}').render(
        Context({"pairs": [("yes", "Yes"), ("no", "No")]})
    )
    assert _checked_in(tag) == []  # a template list starts empty unless it passes selected


@pytest.mark.sweep
def test_single_mode_is_radios_with_one_pk_and_an_optional_none_row(tour):
    league = LeagueFactory(tournament=tour, name="Soccer Entry")
    alpha, beta = TeamFactory(league=league, name="Alpha"), TeamFactory(league=league, name="Beta")
    F = _team_form(required=True)
    html = str(F(initial={"team": alpha.pk})["team"])
    assert 'role="radiogroup"' in html and "Soccer Entry" in html
    # Two team rows: no "none" row (required) and no heading tick (single).
    assert html.count('type="radio"') == 2 and 'type="checkbox"' not in html
    assert re.search(rf'value="{alpha.pk}"[^>]*checked', html) and html.count("checked") == 1

    form = F(QueryDict(f"team={beta.pk}"))
    assert form.is_valid() and form.cleaned_data["team"] == beta
    # The new pick replaces the old one.
    again = str(form["team"])
    assert re.search(rf'value="{beta.pk}"[^>]*checked', again) and again.count("checked") == 1
    assert not F(QueryDict("")).is_valid()
    # A required list of model objects starts empty and says required.
    assert _checked_in(str(F()["team"])) == []
    assert _checked_in(str(F({})["team"])) == []  # the re-render ticks nothing either

    # An optional one has a none row that clears.
    F = _team_form(required=False)
    html = str(F()["team"])
    assert re.search(r'value=""[^>]*checked', html) and ">None</label>" in html
    form = F(QueryDict(f"team={alpha.pk}"))
    assert form.is_valid() and form.cleaned_data["team"] == alpha
    form = F(QueryDict("team="), initial={"team": alpha.pk})
    assert form.is_valid() and form.cleaned_data["team"] is None
