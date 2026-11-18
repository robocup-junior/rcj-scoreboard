"""Locations: soccer fields, rescue fields, rooms and other places in one list."""

import datetime

import pytest
from django.urls import reverse

from core.models import tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from rescue.tests.factories import RescueRunFactory

pytestmark = pytest.mark.django_db


def _calendar_data(client, tournament):
    return client.get(reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})).json()


def _rescue_stage(tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    return StageFactory(league=rescue, league_app="rescue", stage_type="line")


def test_a_rescue_field_without_a_number_is_a_column_under_rescue_fields(host_client, tournament):
    _rescue_stage(tournament)
    response = host_client.post(
        reverse("rescue:fields", kwargs={"slug": tournament.slug}), {"name": "Line A"}
    )
    assert response.status_code == 302

    page = host_client.get(reverse("rescue:fields", kwargs={"slug": tournament.slug}))
    assert "Line A" in page.content.decode()
    column = next(
        t for t in _calendar_data(host_client, tournament)["tables"] if t["name"] == "Line A"
    )
    assert column["groupLabel"] == "Rescue fields"


def test_a_soccer_field_still_needs_a_number(host_client, tournament, league):
    url = reverse(
        "tournament:field_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    response = host_client.post(url, {"name": "Main", "short_name": "M", "scope": "any"})
    assert response.status_code == 400
    assert "Field name must contain a number." in response.content.decode()
    assert "Field short name must contain a number." in response.content.decode()
    assert not tournament.fields.exists()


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
