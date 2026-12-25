"""Activity filters retain local historical objects without widening page or CSV."""

import csv
import io

import pytest
from auditlog.models import LogEntry

from core.activity.filters import ActivityFilter
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory, TournamentFactory
from soccer.tests.factories import RefereeFactory
from tests.facets import scenario
from tests.helpers import tags, url

pytestmark = pytest.mark.django_db


def make_object(kind, tournament, label):
    if kind == "league":
        return LeagueFactory(tournament=tournament, name=label)
    if kind == "team":
        return TeamFactory(league__tournament=tournament, name=label)
    if kind == "referee":
        return RefereeFactory(tournament=tournament, person__first_name=label)
    return FieldFactory(tournament=tournament, name=label)


@pytest.mark.parametrize("kind", ["team", "referee"])
def facet_deleted_object_selection_survives(host_client, tournament, kind):
    tracked = make_object(kind, tournament, "Retained marker")
    historical_id = tracked.pk
    tracked.delete()
    other = make_object(kind, tournament, "Unrelated marker")
    unrelated = set(LogEntry.objects.get_for_object(other).values_list("pk", flat=True))
    response = host_client.get(url("activity", tournament), {kind: str(historical_id)})
    assert response.status_code == 200
    selected = getattr(response.context["filter"], {"team": "teams"}.get(kind, kind + "s"))
    assert selected == (historical_id,)
    assert not unrelated.intersection(e.pk for e in response.context["page_obj"])
    inputs = tags(response, "input")
    assert any(
        i.get("name") == kind
        and i.get("value") == str(historical_id)
        and "checked" in i
        and "disabled" not in i
        for i in inputs
    )
    saved = host_client.get(url("activity", tournament))
    assert saved.context["filter"] == response.context["filter"]
    export = host_client.get(url("activity_csv", tournament), {kind: str(historical_id)})
    rows = list(csv.reader(io.StringIO(b"".join(export.streaming_content).decode())))
    exported = " ".join(" ".join(row) for row in rows[1:])
    assert "Retained marker" in exported and "Unrelated marker" not in exported


def test_foreign_historical_and_unknown_ids_do_not_become_local_selections(tournament):
    foreign_tournament = TournamentFactory()
    for kind in ("league", "team", "referee", "field"):
        foreign = make_object(kind, foreign_tournament, "Foreign marker")
        foreign_id = foreign.pk
        foreign.delete()
        assert ActivityFilter.from_query({kind: str(foreign_id)}, tournament) == ActivityFilter()
        unknown = {kind: "9223372036854775807"}
        assert ActivityFilter.from_query(unknown, tournament) == ActivityFilter()


def test_mixed_live_deleted_and_foreign_selection_keeps_only_local_history(tournament, host_client):
    deleted = make_object("team", tournament, "Earlier marker")
    historical_id = deleted.pk
    deleted.delete()
    live = make_object("team", tournament, "Live marker")
    foreign = make_object("team", TournamentFactory(), "Foreign marker")
    selected = [historical_id, live.pk, foreign.pk, 9223372036854775807]
    response = host_client.get(url("activity", tournament), {"team": selected})
    assert response.context["filter"].teams == tuple(sorted([historical_id, live.pk]))
    checked = [
        i["value"] for i in tags(response, "input") if i.get("name") == "team" and "checked" in i
    ]
    resubmitted = host_client.get(url("activity", tournament), {"team": checked})
    assert resubmitted.context["filter"].teams == response.context["filter"].teams
    # Several leagues can be picked as well.
    leagues = [live.league_id, deleted.league_id, foreign.league_id, 9223372036854775807]
    response = host_client.get(url("activity", tournament), {"league": leagues})
    assert set(response.context["filter"].leagues) == {live.league_id, deleted.league_id}
    assert "league=" in response.context["query"]


test_deleted_object_selection_survives_page_saved_filter_and_csv = pytest.mark.sweep(
    scenario("host_client", "tournament")
)
