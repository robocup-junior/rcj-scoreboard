"""Activity filters retain local historical objects without widening page or CSV."""

from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.activity.page import ActivityFilter
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory, TournamentFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def url(tournament, csv=False):
    name = "activity_csv" if csv else "activity"
    return reverse("tournament:" + name, kwargs={"slug": tournament.slug})


class Inputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.inputs = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            self.inputs.append(dict(attrs))


def test_calendar_source_can_render_and_restore_saved_filter(host_client, tournament):
    host_client.raise_request_exception = False
    response = host_client.get(url(tournament), {"source": "ical"})
    assert response.status_code == 200
    assert response.context["filter"].source == "ical"
    response = host_client.get(url(tournament))  # restored
    assert response.status_code == 200
    assert response.context["filter"].source == "ical"


def make_object(kind, tournament, label):
    if kind == "league":
        return LeagueFactory(tournament=tournament, name=label)
    if kind == "team":
        return TeamFactory(league__tournament=tournament, name=label)
    if kind == "referee":
        return RefereeFactory(tournament=tournament, person__first_name=label)
    return FieldFactory(tournament=tournament, name=label)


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
    response = host_client.get(url(tournament), {"team": selected})
    assert response.context["filter"].teams == tuple(sorted([historical_id, live.pk]))
    checked = [
        i["value"]
        for i in Inputs(response.content.decode()).inputs
        if i.get("name") == "team" and "checked" in i
    ]
    resubmitted = host_client.get(url(tournament), {"team": checked})
    assert resubmitted.context["filter"].teams == response.context["filter"].teams
