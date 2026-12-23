"""Table type on fields and leagues, and natural number order (#377 part A)."""

import pytest
from django.urls import reverse

from core.forms.league import LeagueForm
from core.models import League
from core.tests.factories import FieldFactory, LeagueFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _fields_url(league):
    return reverse("tournament:locations", kwargs={"slug": league.tournament.slug})


def test_fields_show_and_store_their_table_type_in_number_order(host_client, league):
    for name, kind in [("Table 10", "2v2"), ("Table 2", "1v1"), ("Table 1", "other")]:
        FieldFactory(tournament=league.tournament, name=name, table_type=kind)
    page = host_client.get(_fields_url(league))
    columns = [(t["name"], t["typeLine"]) for t in page.context["data"]["tables"]]
    assert columns == [("Table 1", ""), ("Table 2", "1v1"), ("Table 10", "2v2")]
    # The detail shows the type; creating stores it.
    ten = league.tournament.fields.get(name="Table 10")
    locations = page.context["panel_data"]["locations"]
    assert next(loc for loc in locations if loc["id"] == ten.pk)["type"] == "2v2"
    response = host_client.post(
        reverse("tournament:locations_add", kwargs={"slug": league.tournament.slug}),
        {"group": "soccer", "table_type": "1v1", "prefix": "Court", "count": "1"},
    )
    assert response.status_code == 302
    assert league.tournament.fields.get(name="Court 1").table_type == "1v1"
    # Editing a league keeps its table type.
    soccer = LeagueFactory(tournament=league.tournament, table_type="1v1")
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": league.tournament.slug, "abbrev": soccer.abbrev},
    )
    assert host_client.get(url).context["form"]["table_type"].value() == "1v1"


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


def test_league_form_stores_the_table_type_for_soccer_only():
    form = LeagueForm(data=_soccer(table_type="2v2"))
    assert form.is_valid(), form.errors
    assert form.cleaned_data["table_type"] == "2v2"
    form = LeagueForm(data=_soccer())
    assert form.is_valid(), form.errors
    assert form.cleaned_data["table_type"] == ""  # empty by default
    form = LeagueForm(
        data={
            "name": "Maze",
            "abbrev": "MZ",
            "league_type": League.Type.ONSTAGE,
            "table_type": "1v1",
        }
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["table_type"] == ""  # cleared outside soccer
