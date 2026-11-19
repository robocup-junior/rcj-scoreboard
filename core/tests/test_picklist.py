"""The pick list (core.widgets.PickList, static/js/picklist.js): markup and POST round-trip.

The script itself is not unit-tested; these tests cover the markup it works on and the form shapes.
"""

import pytest

from core.forms.mail import MailComposeForm
from core.models import Team
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from core.widgets import PickGroup, PickList

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour():
    return TournamentFactory()


def test_first_group_is_listed_first():
    choices = [(PickGroup("Rescue"), [(1, "a")]), (PickGroup("Soccer"), [(2, "b")])]
    html = str(PickList(choices=choices, first_group="Soccer").render("l", []))
    assert html.index("Soccer") < html.index("Rescue")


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


def test_mail_recipients_group_headings_name_the_league(tour):
    league = LeagueFactory(tournament=tour, name="Soccer Entry", abbrev="SE")
    TeamFactory(league=league, name="RoboRats")
    form = MailComposeForm(teams=Team.objects.filter(league__tournament=tour))
    html = str(form["teams"])
    assert "Soccer Entry (SE)" in html and "RoboRats" in html
