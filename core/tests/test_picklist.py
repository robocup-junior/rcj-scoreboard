"""The pick list widget (core.widgets.PickList, static/js/picklist.js): markup and POST round-trip.

Widget-level tests only; the conversions of existing forms are tested at step 7.
"""

import pytest
from django import forms
from django.http import QueryDict

from core.widgets import PickGroup, PickList

pytestmark = pytest.mark.django_db


def test_flat_list_is_checkboxes_in_given_order_and_never_a_select():
    html = str(PickList(choices=[(2, "Beta"), (1, "Alpha")]).render("teams", ["1"]))
    assert "data-picklist" in html and "<select" not in html
    assert html.index("Beta") < html.index("Alpha")
    assert html.count('type="checkbox"') == 2 and html.count("checked") == 1


def test_groups_nest_two_levels_with_counts():
    choices = [
        (
            PickGroup("Soccer"),
            [(PickGroup("Soccer Entry (SE)"), [(1, "Kickbots"), (2, "RoboRats")])],
        ),
        (PickGroup("Rescue"), [(3, "Finders")]),
    ]
    html = str(PickList(choices=choices).render("teams", ["2"]))
    assert html.count("data-pl-group") == 3
    assert 'data-depth="1"' in html
    assert html.count("1 of 2") == 2 and "0 of 1" in html
    assert html.index("Soccer Entry") < html.index("RoboRats") < html.index("Rescue")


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


def test_first_group_is_listed_first():
    choices = [(PickGroup("Rescue"), [(1, "a")]), (PickGroup("Soccer"), [(2, "b")])]
    html = str(PickList(choices=choices, first_group="Soccer").render("l", []))
    assert html.index("Soccer") < html.index("Rescue")


def test_popover_renders_a_button_and_a_panel():
    html = str(PickList(choices=[(1, "Kickbots")], popover="Leagues").render("l", []))
    assert "data-pl-popover" in html and "Leagues" in html


def test_template_tag_renders_outside_a_form():
    html = render_to_string_tag()
    assert "data-picklist" in html and 'data-team=""' in html and "Kickbots" in html


def render_to_string_tag():
    from django.template import Context, Template

    return Template(
        '{% load picklist_tags %}{% picklist "teams" groups selected=ids option_attrs=attrs id="t" %}'
    ).render(
        Context(
            {
                "groups": [(PickGroup("SE"), [(1, "Kickbots")])],
                "ids": [1],
                "attrs": {"data-team": ""},
            }
        )
    )
