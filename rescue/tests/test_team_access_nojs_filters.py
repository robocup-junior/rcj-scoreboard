"""The Team access filters work with or without JavaScript."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


def test_nojs_filters_selected_leagues_and_name_while_live_mode_keeps_all_rows(
    host_client, tournament
):
    first = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R1")
    second = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R2")
    target = TeamFactory(league=first, name="Alpha rescue")
    TeamFactory(league=first, name="Beta rescue")
    TeamFactory(league=second, name="Alpha other league")
    TeamFactory(league__league_type="rescue", name="Foreign team")
    url = reverse("rescue:document_config_teams", kwargs={"slug": tournament.slug})
    params = {"league": [first.abbrev], "q": "ALPHA"}
    response = host_client.get(url, params)
    assert response.status_code == 200
    assert [row["team"].pk for row in response.context["rows"] if row["visible"]] == [target.pk]
    assert response.context["selected_leagues"] == [first.abbrev]
    assert response.context["q"] == "ALPHA"
    assert b'data-search="beta rescue" hidden' in response.content
    assert b'data-search="alpha rescue" hidden' not in response.content
    assert len(response.context["rows"]) == 3
    empty = host_client.get(url, {"q": "no matching team"})
    assert empty.context["visible_count"] == 0
    assert b'<tr id="team-filter-empty">' in empty.content


def test_nojs_multiple_leagues_and_empty_selection(host_client, tournament):
    first = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R1")
    second = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R2")
    third = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="R3")
    expected = {TeamFactory(league=first).pk, TeamFactory(league=second).pk}
    TeamFactory(league=third)
    url = reverse("rescue:document_config_teams", kwargs={"slug": tournament.slug})
    selected = host_client.get(url, {"league": [first.abbrev, second.abbrev]})
    assert {row["team"].pk for row in selected.context["rows"] if row["visible"]} == expected
    unfiltered = host_client.get(url, {})
    assert sum(row["visible"] for row in unfiltered.context["rows"]) == 3


def test_shipped_live_filter_can_widen_a_server_filtered_deep_link():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = Path(__file__).parent / "js/team_access_filter.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    state = json.loads(result.stdout)
    assert state["initial"] == [False, True]
    assert state["widened"] == [False, False]
    assert state["count"] == "2"
