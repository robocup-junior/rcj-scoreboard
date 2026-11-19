"""Field writes on the Fields & rooms page need the fields capability in every league the field
serves.

A location belongs to one group (soccer fields, rescue fields, ...) and serves only leagues of
that group; a field with no league serves every league of its group. A role covers every league
of the caller's sport, so a committee writes its own sport's fields and only reads the others.

No built-in role holds ``tournament.fields.manage`` below the host today; these tests give the
two committees the capability, which is what makes the league-by-league rule observable. (The
rescue committee's own rule for rescue fields is in ``test_locations_page``.)
"""

import dataclasses

import pytest
from django.test import Client
from django.urls import reverse

from core.models import Field
from core.roles import ROLES, Cap
from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def committees_hold_the_fields_capability(monkeypatch):
    for key in ("soccer.committee", "rescue.committee"):
        role = ROLES[key]
        monkeypatch.setitem(
            ROLES, key, dataclasses.replace(role, caps=role.caps | {Cap.TOURNAMENT_FIELDS_MANAGE})
        )


@pytest.fixture
def soccer_league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SIR", name="Soccer IR")


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue"
    )


@pytest.fixture
def soccer_client(tournament):
    client = Client()
    client.force_login(make_caller("soccer.committee", tournament))
    return client


def _page(tournament):
    return reverse("tournament:locations", kwargs={"slug": tournament.slug})


def _field(tournament, *leagues, name="Table 1", group="soccer"):
    field = FieldFactory(tournament=tournament, name=name, short_name="T1", group=group)
    field.leagues.set(leagues)
    return field


def _save(client, field, *leagues, **extra):
    data = {"action": "save", "pk": field.pk, "name": field.name, "table_type": "1v1"}
    return client.post(
        _page(field.tournament), {**data, "leagues": [lg.pk for lg in leagues], **extra}
    )


def _locations(client, tournament):
    return {
        loc["name"]: loc["writable"]
        for loc in client.get(_page(tournament)).context["panel_data"]["locations"]
    }


@pytest.mark.parametrize("serves", ["listed", "any"])
def test_a_committee_cannot_write_another_sports_field(
    soccer_client, tournament, soccer_league, rescue_league, serves
):
    leagues = [rescue_league] if serves == "listed" else []
    field = _field(tournament, *leagues, name="Line A", group="rescue")
    window = FieldAvailabilityFactory(field=field)
    _save(soccer_client, field, name="Line B")
    soccer_client.post(_page(tournament), {"action": "delete", "pk": field.pk})
    field.refresh_from_db()
    assert field.name == "Line A"
    assert FieldAvailability.objects.filter(pk=window.pk).exists()


def test_committee_writes_a_field_serving_only_its_own_leagues(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    assert _locations(soccer_client, tournament)["Table 1"] is True
    assert _save(soccer_client, field, soccer_league, name="Table 7").status_code == 302
    field.refresh_from_db()
    assert field.name == "Table 7"
    response = soccer_client.post(_page(tournament), {"action": "delete", "pk": field.pk})
    assert response.status_code == 302
    assert not Field.objects.filter(pk=field.pk).exists()


def test_a_committee_reads_the_other_sports_fields_without_writing_them(
    soccer_client, tournament, soccer_league, rescue_league
):
    mine = _field(tournament, soccer_league, name="Table 2")
    _field(tournament, rescue_league, name="Line A", group="rescue")
    assert mine
    # The soccer committee does not see rescue leagues' schedules, so not their fields either.
    assert _locations(soccer_client, tournament) == {"Table 2": True}


def test_a_committee_cannot_move_a_field_into_another_sports_league(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    response = _save(soccer_client, field, soccer_league, rescue_league)
    assert response.status_code == 400  # the panel again, with the reason
    assert "valid choice" in response.context["panel_data"]["panel"]["error"]
    assert set(field.leagues.all()) == {soccer_league}


def test_a_committee_may_open_its_field_to_every_league_of_its_sport(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    assert _save(soccer_client, field).status_code == 302
    assert not field.leagues.exists()
    assert set(Field.usable_by(soccer_league)) == {field}
    assert not Field.usable_by(rescue_league).exists()


def test_the_panel_offers_only_the_leagues_the_caller_controls(
    soccer_client, tournament, soccer_league, rescue_league
):
    LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    page = soccer_client.get(_page(tournament))
    writable = page.context["panel_data"]["writableLeagues"]
    assert writable["soccer"] == [soccer_league.pk, tournament.leagues.get(abbrev="SV").pk]
    assert writable["rescue"] == []
    # The test grants the fields capability tournament-wide, so rooms come with it.
    assert [g["group"] for g in page.context["add_groups"]] == ["soccer", "room"]


def test_add_cannot_take_a_foreign_league_but_can_take_its_own(
    soccer_client, tournament, soccer_league, rescue_league
):
    add = {"action": "add", "group": "soccer", "table_type": "1v1", "prefix": "Table", "count": "1"}
    response = soccer_client.post(
        _page(tournament), {**add, "leagues": [soccer_league.pk, rescue_league.pk]}
    )
    assert response.status_code == 400
    assert response.context["panel_data"]["panel"]["error"] == "Pick only leagues you manage."
    assert not Field.objects.filter(tournament=tournament).exists()
    response = soccer_client.post(_page(tournament), {**add, "leagues": [soccer_league.pk]})
    assert response.status_code == 302
    assert list(Field.objects.get(name="Table 1").leagues.all()) == [soccer_league]


def test_the_host_saves_a_rescue_field_without_a_number(host_client, tournament, rescue_league):
    field = _field(tournament, rescue_league, name="Line A", group="rescue")
    response = _save(host_client, field, rescue_league, name="Line B", table_type="maze")
    assert response.status_code == 302
    field.refresh_from_db()
    assert (field.name, field.group, field.table_type) == ("Line B", "rescue", "maze")
