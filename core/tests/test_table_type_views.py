"""Table type on fields and leagues, and natural number order (#377 part A)."""

import pytest
from django.urls import reverse

from core.forms.tournament import LeagueForm
from core.models import League
from core.tests.factories import FieldFactory, LeagueFactory

pytestmark = pytest.mark.django_db


def _fields_url(league):
    return reverse(
        "tournament:field_list", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def test_field_list_is_in_number_order_and_shows_the_type(host_client, league):
    for name, kind in [("Table 10", "2v2"), ("Table 2", "1v1"), ("Table 1", "other")]:
        FieldFactory(tournament=league.tournament, name=name, table_type=kind)
    page = host_client.get(_fields_url(league))
    assert [f.name for f in page.context["fields"]] == ["Table 1", "Table 2", "Table 10"]
    html = page.content.decode()
    assert '<span class="badge text-bg-secondary">Soccer 1v1</span>' in html
    assert '<span class="badge text-bg-secondary">Soccer 2v2</span>' in html


def test_field_detail_shows_the_type(host_client, league):
    field = FieldFactory(tournament=league.tournament, table_type="2v2")
    url = reverse(
        "tournament:field_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": field.pk},
    )
    import re

    html = host_client.get(url).content.decode()
    # The field page is the edit form: the field's own type is the ticked radio.
    assert re.search(r'<input[^>]*name="table_type"[^>]*value="2v2"[^>]*checked', html) or (
        re.search(r'<input[^>]*value="2v2"[^>]*name="table_type"[^>]*checked', html)
    )


def test_create_stores_the_table_type(host_client, league):
    url = reverse(
        "tournament:field_create",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    response = host_client.post(
        url,
        {"name": "Table 5", "short_name": "T5", "table_type": "1v1", "scope": "any"},
    )
    assert response.status_code == 302
    assert league.tournament.fields.get(name="Table 5").table_type == "1v1"
    page = host_client.get(url)
    assert b'name="table_type"' in page.content
    assert b"data-create" in page.content


def test_edit_form_does_not_carry_the_create_marker(host_client, league):
    field = FieldFactory(tournament=league.tournament)
    url = reverse(
        "tournament:field_edit",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": field.pk},
    )
    assert b"data-create" not in host_client.get(url).content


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
