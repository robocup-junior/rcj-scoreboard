"""Locations: soccer fields, rescue fields, rooms and other places in one list."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory

pytestmark = pytest.mark.django_db


def _calendar_data(client, tournament):
    return client.get(reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})).json()


def _rescue_league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")


def _rescue_stage(tournament):
    return StageFactory(league=_rescue_league(tournament), league_app="rescue", stage_type="line")


@pytest.mark.parametrize(
    ("name", "short"),
    [("Line A", "Line A"), ("Maze arena by the main stage", "Maze arena by the ma")],
)
def test_a_rescue_field_without_a_number_is_a_column_under_rescue_fields(
    host_client, tournament, name, short
):
    _rescue_stage(tournament)
    response = host_client.post(
        reverse("rescue:fields", kwargs={"slug": tournament.slug}), {"name": name}
    )
    assert response.status_code == 302

    page = host_client.get(reverse("rescue:fields", kwargs={"slug": tournament.slug}))
    assert name in page.content.decode()
    column = next(t for t in _calendar_data(host_client, tournament)["tables"] if t["name"] == name)
    assert (column["groupLabel"], column["short"]) == ("Rescue fields", short)


@pytest.mark.parametrize(("name", "short"), [("Main", "M"), ("Centre court", "CC")])
def test_a_soccer_field_still_needs_a_number(host_client, tournament, league, name, short):
    url = reverse(
        "tournament:field_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    response = host_client.post(url, {"name": name, "short_name": short, "scope": "any"})
    assert response.status_code == 400
    assert "Field name must contain a number." in response.content.decode()
    assert "Field short name must contain a number." in response.content.decode()
    assert not tournament.fields.exists()


@pytest.mark.parametrize("sport", ["soccer", "rescue"])
def test_a_league_fields_page_makes_locations_of_its_own_kind(host_client, tournament, sport):
    league = LeagueFactory(tournament=tournament, abbrev="LG", league_type=sport)
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev}
    response = host_client.post(
        reverse("tournament:field_create", kwargs=kwargs),
        {"name": "Arena", "short_name": "AR", "scope": "any"},
    )
    listed = host_client.get(reverse("tournament:field_list", kwargs=kwargs)).content.decode()
    if sport == "soccer":
        assert response.status_code == 400
        assert "Field name must contain a number." in response.content.decode()
        assert not tournament.fields.exists()
    else:
        assert response.status_code == 302
        assert tournament.fields.get(name="Arena").group == "rescue"
        assert "Arena" in listed


def test_a_run_sits_on_its_rescue_field_not_on_a_soccer_table_with_the_same_id(
    host_client, tournament, league
):
    soccer_table = FieldFactory(tournament=tournament, name="Field 1")
    stage = _rescue_stage(tournament)
    host_client.post(reverse("rescue:fields", kwargs={"slug": tournament.slug}), {"name": "Line A"})
    line_a = tournament.fields.get(name="Line A")
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10), tzinfo=tournament_tz(tournament)
    )
    run = RescueRunFactory(stage=stage, field=line_a, start_time=start, map=None)

    data = _calendar_data(host_client, tournament)
    shown = next(m for m in data["matches"] if m["kind"] == "run" and m["id"] == run.pk)
    assert shown["table"] == line_a.pk != soccer_table.pk
    assert {t["id"] for t in data["tables"]} == {soccer_table.pk, line_a.pk}


@pytest.mark.parametrize("with_item", [True, False])
def test_a_rescue_column_without_rescue_leagues_shows_only_under_a_calendar_item(
    client_for, tournament, league, with_item
):
    line_a = RescueFieldFactory(tournament=tournament, name="Line A")
    if with_item:
        start = datetime.datetime.combine(
            tournament.start_date, datetime.time(14), tzinfo=tournament_tz(tournament)
        )
        item = TeamEvent.objects.create(
            tournament=tournament,
            name="Briefing",
            kind="briefing",
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=30),
            published_at=timezone.now(),
        )
        item.fields.set([line_a])

    # A soccer committee neither sees a rescue league nor may set this field's hours.
    data = _calendar_data(client_for("soccer.committee"), tournament)
    assert (line_a.pk in {t["id"] for t in data["tables"]}) is with_item
