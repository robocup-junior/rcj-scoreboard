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


def test_the_committee_writes_the_fields_of_its_own_sport_and_only_reads_the_others(
    soccer_client, host_client, tournament, soccer_league, rescue_league
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    # A committee cannot write another sport's field, listed or open to every league.
    for serves in ([rescue_league], []):
        other = _field(tournament, *serves, name=f"Line {len(serves)}", group="rescue")
        window = FieldAvailabilityFactory(field=other)
        _save(soccer_client, other, name="Line B")
        soccer_client.post(_page(tournament), {"action": "delete", "pk": other.pk})
        other.refresh_from_db()
        assert other.name == f"Line {len(serves)}"
        assert FieldAvailability.objects.filter(pk=window.pk).exists()
    # It does not see the other sport's fields at all, and writes its own; the panel offers only
    # the leagues it controls.
    field = _field(tournament, soccer_league)
    page = soccer_client.get(_page(tournament))
    assert {loc["name"]: loc["writable"] for loc in page.context["panel_data"]["locations"]} == {
        "Table 1": True
    }
    writable = page.context["panel_data"]["writableLeagues"]
    assert writable["soccer"] == [soccer_league.pk, tournament.leagues.get(abbrev="SV").pk]
    assert writable["rescue"] == []
    # Rooms are hosts' (adding as editing), whatever capability a committee holds.
    assert [g["group"] for g in page.context["add_groups"]] == ["soccer"]
    # It cannot move a field into another sport's league ...
    response = _save(soccer_client, field, soccer_league, rescue_league)
    assert response.status_code == 400  # the panel again, with the reason
    assert "valid choice" in response.context["panel_data"]["panel"]["error"]
    assert set(field.leagues.all()) == {soccer_league}
    # ... but renames it, may open it to every league of its sport, and deletes it.
    assert _save(soccer_client, field, soccer_league, name="Table 7").status_code == 302
    field.refresh_from_db()
    assert field.name == "Table 7"
    assert _save(soccer_client, field).status_code == 302
    assert not field.leagues.exists()
    assert set(Field.usable_by(soccer_league)) == {field}
    assert field not in Field.usable_by(rescue_league)
    response = soccer_client.post(_page(tournament), {"action": "delete", "pk": field.pk})
    assert response.status_code == 302
    assert not Field.objects.filter(pk=field.pk).exists()
    # Add cannot take a foreign league but can take its own.
    add = {"group": "soccer", "table_type": "1v1", "prefix": "Added", "count": "1"}
    url = reverse("tournament:locations_add", kwargs={"slug": tournament.slug})
    response = soccer_client.post(url, {**add, "leagues": [soccer_league.pk, rescue_league.pk]})
    assert response.status_code == 400
    assert response.context["error"] == "Pick only leagues you manage."
    assert not Field.objects.filter(name="Added 1").exists()
    response = soccer_client.post(url, {**add, "leagues": [soccer_league.pk]})
    assert response.status_code == 302
    assert list(Field.objects.get(name="Added 1").leagues.all()) == [soccer_league]
    # The host saves a rescue field without a number.
    rescue = _field(tournament, rescue_league, name="Line C0", group="rescue")
    response = _save(host_client, rescue, rescue_league, name="Line C", table_type="maze")
    assert response.status_code == 302
    rescue.refresh_from_db()
    assert (rescue.name, rescue.group, rescue.table_type) == ("Line C", "rescue", "maze")
