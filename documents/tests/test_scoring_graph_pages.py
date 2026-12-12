"""The Scoring graphs pages: the library, a tournament's copies, the editor and the pickers."""

import copy
import json

import pytest
from django.urls import reverse

from core.rule_graph.model import content_hash
from documents.graphs import bundled, library
from documents.models import ScoringGraph
from documents.tests.factories import DocumentFactory
from interviews.tests.factories import InterviewFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def site_graph():
    """The default document graph, as a site library row."""
    library.load_bundled()
    return library.default_for("document")


@pytest.fixture
def graph_copy(tournament, site_graph):
    return library.copy_one(site_graph, tournament)


def list_url(tournament):
    return reverse("documents:scoring_graphs", kwargs={"slug": tournament.slug})


def edit_url(graph):
    return reverse(
        "documents:scoring_graph_edit", kwargs={"slug": graph.tournament.slug, "pk": graph.pk}
    )


def post_list(client, tournament, **data):
    return client.post(list_url(tournament), data)


def test_loading_the_bundled_graphs_fills_the_library(admin_client):
    admin_client.post(reverse("documents:scoring_library"), {"action": "load"})

    assert library.library_rows().count() == len(bundled.LIBRARY)


def test_the_first_listing_of_a_fresh_site_loads_the_bundled_graphs(host_client, tournament):
    assert not library.library_rows().exists()

    host_client.get(list_url(tournament))

    assert library.library_rows().count() == len(bundled.LIBRARY)


def test_copy_to_tournament_keeps_the_library_row_as_source(host_client, tournament, site_graph):
    post_list(host_client, tournament, action="copy_library", graph=site_graph.pk)

    copy_row = ScoringGraph.objects.get(tournament=tournament)
    assert (copy_row.source, copy_row.definition) == (site_graph, site_graph.definition)


def test_update_from_library_replaces_the_copys_graph(
    host_client, tournament, site_graph, graph_copy
):
    site_graph.definition = {**site_graph.definition, "name": "Changed in the library"}
    site_graph.save()

    post_list(host_client, tournament, action="update", graph=graph_copy.pk)

    graph_copy.refresh_from_db()
    assert graph_copy.definition["name"] == "Changed in the library"


def test_a_graph_in_use_is_not_deleted(host_client, tournament, league, graph_copy):
    DocumentFactory(league=league, scoring_graph=graph_copy)

    post_list(host_client, tournament, action="delete", graph=graph_copy.pk)

    assert ScoringGraph.objects.filter(pk=graph_copy.pk).exists()


def test_an_unused_graph_is_deleted(host_client, tournament, graph_copy):
    post_list(host_client, tournament, action="delete", graph=graph_copy.pk)

    assert not ScoringGraph.objects.filter(pk=graph_copy.pk).exists()


def save(client, graph, definition):
    return client.post(
        edit_url(graph),
        {
            "action": "save",
            "graph": json.dumps(definition),
            "base_hash": content_hash(graph.definition),
        },
    )


def test_saving_the_editor_stores_the_graph(host_client, graph_copy):
    edited = copy.deepcopy(graph_copy.definition)
    next(n for n in edited["nodes"] if n["type"] == "trim")["settings"]["drop"] = 2

    save(host_client, graph_copy, edited)

    graph_copy.refresh_from_db()
    trim = next(n for n in graph_copy.definition["nodes"] if n["type"] == "trim")
    assert trim["settings"]["drop"] == 2


def test_a_graph_with_errors_is_not_stored(host_client, graph_copy):
    before = graph_copy.definition
    unwired = {**copy.deepcopy(before), "links": []}

    response = save(host_client, graph_copy, unwired)

    graph_copy.refresh_from_db()
    assert (response.status_code, graph_copy.definition) == (400, before)


def test_the_document_picker_saves_the_chosen_graph(host_client, tournament, league, graph_copy):
    document = DocumentFactory(league=league)
    url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": document.pk},
    )
    form = host_client.get(url).context["form"]
    data = {n: ("" if form[n].value() is None else form[n].value()) for n in form.fields}
    data.update(blocks_editor="json", blocks_json="[]", scoring_graph=graph_copy.pk)

    host_client.post(url, data)

    document.refresh_from_db()
    assert document.scoring_graph == graph_copy


def test_edit_graph_makes_and_links_the_default_copy(host_client, tournament, league):
    interview = InterviewFactory(league=league)
    url = reverse(
        "documents:scoring_graph_open",
        kwargs={"slug": tournament.slug, "kind": "interview", "pk": interview.pk},
    )

    response = host_client.post(url)

    interview.refresh_from_db()
    assert interview.scoring_graph.tournament == tournament
    assert response.url == edit_url(interview.scoring_graph)


def test_a_committee_of_another_sport_cannot_open_or_edit_a_leagues_graph(
    client_for, tournament, league, graph_copy
):
    """The default league is Soccer's: a Rescue committee must not change its scores."""
    interview = InterviewFactory(league=league, scoring_graph=graph_copy)
    rescue = client_for("rescue.committee")
    soccer = client_for("soccer.committee")
    open_url = reverse(
        "documents:scoring_graph_open",
        kwargs={"slug": tournament.slug, "kind": "interview", "pk": interview.pk},
    )

    assert rescue.post(open_url).status_code == 404
    assert rescue.get(edit_url(graph_copy)).status_code == 404
    assert (
        rescue.post(list_url(tournament), {"action": "delete", "graph": graph_copy.pk}).status_code
        == 404
    )
    assert soccer.post(open_url).status_code == 302
    assert soccer.get(edit_url(graph_copy)).status_code == 200
