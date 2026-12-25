"""Activity filters retain local historical objects without widening page or CSV."""

import csv
import io
from html.parser import HTMLParser

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.activity.filters import ActivityFilter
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


@pytest.mark.sweep
def test_deleted_object_selection_survives_page_saved_filter_and_csv(host_client, tournament):
    """Two kinds (a live-object filter and a person filter) in the default run: each kind costs
    three page loads and an export; the other two share the code and run in the sweep."""
    for kind in ("team", "referee"):
        _deleted_object_selection_survives(host_client, tournament, kind)


@pytest.mark.sweep
def test_deleted_object_selection_survives_for_the_other_kinds(host_client, tournament):
    for kind in ("league", "field"):
        _deleted_object_selection_survives(host_client, tournament, kind)


def _deleted_object_selection_survives(host_client, tournament, kind):
    tracked = make_object(kind, tournament, "Retained marker")
    historical_id = tracked.pk
    tracked.delete()
    other = make_object(kind, tournament, "Unrelated marker")
    unrelated = set(LogEntry.objects.get_for_object(other).values_list("pk", flat=True))
    response = host_client.get(url(tournament), {kind: str(historical_id)})
    assert response.status_code == 200
    selected = getattr(response.context["filter"], {"team": "teams"}.get(kind, kind + "s"))
    assert selected == (historical_id,)
    assert not unrelated.intersection(e.pk for e in response.context["page_obj"])
    inputs = Inputs(response.content.decode()).inputs
    assert any(
        i.get("name") == kind
        and i.get("value") == str(historical_id)
        and "checked" in i
        and "disabled" not in i
        for i in inputs
    )
    saved = host_client.get(url(tournament))
    assert saved.context["filter"] == response.context["filter"]
    export = host_client.get(url(tournament, csv=True), {kind: str(historical_id)})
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
    response = host_client.get(url(tournament), {"team": selected})
    assert response.context["filter"].teams == tuple(sorted([historical_id, live.pk]))
    checked = [
        i["value"]
        for i in Inputs(response.content.decode()).inputs
        if i.get("name") == "team" and "checked" in i
    ]
    resubmitted = host_client.get(url(tournament), {"team": checked})
    assert resubmitted.context["filter"].teams == response.context["filter"].teams
