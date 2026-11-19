"""Table type on fields and leagues, and natural number order (#377 part A)."""

import pytest
from django.urls import reverse

from core.forms.tournament import LeagueForm
from core.models import League
from core.tests.factories import FieldFactory, LeagueFactory

pytestmark = pytest.mark.django_db


def _fields_url(league):
    return reverse("tournament:locations", kwargs={"slug": league.tournament.slug})


def test_field_list_is_in_number_order_and_shows_the_type(host_client, league):
    for name, kind in [("Table 10", "2v2"), ("Table 2", "1v1"), ("Table 1", "other")]:
        FieldFactory(tournament=league.tournament, name=name, table_type=kind)
    page = host_client.get(_fields_url(league))
    columns = [(t["name"], t["typeLine"]) for t in page.context["data"]["tables"]]
    assert columns == [("Table 1", ""), ("Table 2", "1v1"), ("Table 10", "2v2")]


def test_field_detail_shows_the_type(host_client, league):
    field = FieldFactory(tournament=league.tournament, table_type="2v2")
    locations = host_client.get(_fields_url(league)).context["panel_data"]["locations"]
    assert next(loc for loc in locations if loc["id"] == field.pk)["type"] == "2v2"


def test_create_stores_the_table_type(host_client, league):
    response = host_client.post(
        reverse("tournament:locations_add", kwargs={"slug": league.tournament.slug}),
        {"group": "soccer", "table_type": "1v1", "prefix": "Table", "count": "1"},
    )
    assert response.status_code == 302
    assert league.tournament.fields.get(name="Table 1").table_type == "1v1"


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


def test_league_form_stores_the_table_type_for_soccer():
    form = LeagueForm(data=_soccer(table_type="2v2"))
    assert form.is_valid(), form.errors
    assert form.cleaned_data["table_type"] == "2v2"


def test_league_form_leaves_the_table_type_empty_by_default():
    form = LeagueForm(data=_soccer())
    assert form.is_valid(), form.errors
    assert form.cleaned_data["table_type"] == ""


def test_league_form_clears_the_table_type_outside_soccer():
    form = LeagueForm(
        data={
            "name": "Maze",
            "abbrev": "MZ",
            "league_type": League.Type.ONSTAGE,
            "table_type": "1v1",
        }
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["table_type"] == ""


def test_league_form_page_offers_the_table_type(host_client, tournament):
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    assert b'name="table_type"' in host_client.get(url).content


def test_league_edit_keeps_the_table_type(host_client, tournament):
    league = LeagueFactory(tournament=tournament, table_type="1v1")
    url = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    page = host_client.get(url)
    assert page.context["form"]["table_type"].value() == "1v1"
