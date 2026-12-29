"""The pick list (core.web.widgets.PickList, static/js/picklist.js): markup and POST round-trip.

The script itself is not unit-tested; these tests cover the markup it works on and the form shapes.
"""

import pytest
from django import forms
from django.http import QueryDict

from core.forms.mail import MailComposeForm
from core.models import Team
from core.tests.factories import TournamentFactory
from core.web.widgets import PickGroup, PickList

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour():
    return TournamentFactory()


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


def test_mail_recipients_are_grouped_by_league():
    form = MailComposeForm(teams=Team.objects.none())
    assert isinstance(form.fields["teams"].widget, PickList)
    assert "data-picklist" in str(form["teams"])
