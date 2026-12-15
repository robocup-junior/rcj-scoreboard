"""A site graph names a document (or interview) by its template's uid: the pick list that offers it
and how a league's graph resolves it."""

import pytest

from core.web.widgets import PickGroup
from documents.graphs import adopt, bundled, templates
from documents.graphs.bundled import TEMPLATE_ROLE
from documents.graphs.parts import DOCUMENT, INTERVIEW, Part
from documents.models import ScoringGraph
from documents.tests.factories import DocumentTypeFactory, add_document, site_type, tournament_type
from documents.types import copy_to_tournament
from interviews.templates_lib import copy_to_tournament as copy_interview_template
from interviews.tests.factories import InterviewFactory, InterviewTemplateFactory

pytestmark = pytest.mark.django_db


def role(template, kind=DOCUMENT):
    return f"{kind}#{template.uid}"


def site_graph(*keys, prefix=None):
    """A site graph with one document chain per key (``prefix``: the chain's node id prefix, which
    the editor does not tie to the key)."""
    graph = bundled.new_graph("Site")
    for n, key in enumerate(keys):
        kind = DOCUMENT if key.startswith("document") else INTERVIEW
        chain = bundled.chain_for(
            Part(key, "Document 1" if kind == DOCUMENT else "Interview", kind),
            prefix=prefix and f"{prefix}{n}",
        )
        bundled.add_chain(graph, chain)
    return graph


def picks(graph):
    return [n["settings"]["part"] for n in graph["nodes"] if n["type"] == "assessed"]


def labels(choices):
    """``{value: label}`` of a grouped pick list."""
    out = {}
    for value, label in choices:
        out.update(labels(label) if isinstance(value, PickGroup) else {value: label})
    return out


def test_a_template_node_takes_the_leagues_document_made_from_it_and_a_position_the_rest(
    tournament, league
):
    poster_copy, tdp_copy = (tournament_type(tournament, k) for k in ("poster", "tdp"))
    poster, tdp = add_document(league, poster_copy), add_document(league, tdp_copy)
    graph = site_graph(role(site_type("tdp")), "document#1", prefix="x")
    graph["nodes"][0]["label"] = "Renamed by the editor's pick"  # the chain keeps "Document 1 in %"

    adopted = adopt.adopt(graph, league)

    # The template node follows the copy's uid to the TDP; "document#1" is the first document
    # that no template node took, not the first document.
    assert picks(adopted) == [f"document:{tdp.pk}", f"document:{poster.pk}"]
    assert "Team description paper in %" in [n["label"] for n in adopted["nodes"]]
    assert f"document_{tdp.pk}_trim" in [n["id"] for n in adopted["nodes"]]


def test_a_document_still_traces_to_its_template_when_the_library_template_is_gone(
    tournament, league
):
    site = site_type("poster")
    document = add_document(league, tournament_type(tournament, "poster"))
    site.delete()

    adopted = adopt.adopt(site_graph(role(site)), league)

    assert picks(adopted) == [f"document:{document.pk}"]


@pytest.mark.parametrize(
    ("arrangement", "code", "words"),
    [
        ("none", "template-none", "No document of this league"),
        ("several", "template-several", "One, Two"),
        ("several_one_counting", "template-several", "One, Two"),
        ("not_counting", "template-not-counting", "does not count"),
    ],
)
def test_a_template_node_with_no_single_counting_document_stays_unlinked_with_an_error(
    tournament, league, arrangement, code, words
):
    copy = tournament_type(tournament, "poster")
    other = add_document(league, tournament_type(tournament, "tdp"))
    made = []
    if arrangement.startswith("several"):
        made = [add_document(league, copy, "One"), add_document(league, copy, "Two")]
    if arrangement == "several_one_counting":
        made[1].counts_toward_ranking = False
        made[1].save()
    if arrangement == "not_counting":
        made = [add_document(league, copy)]
        made[0].counts_toward_ranking = False
        made[0].save()
    graph = site_graph(role(site_type("poster")), prefix="x")

    adopted = adopt.adopt(graph, league)

    # The node and its chain stay as written; the league's counting documents join unwired.
    counting = {f"document:{d.pk}" for d in [other, *made] if d.counts_toward_ranking}
    assert set(picks(adopted)) == {role(site_type("poster")), *counting}
    assert "x0_item" in [n["id"] for n in adopted["nodes"]]
    [problem] = templates.template_problems(adopted, league)
    assert (problem.code, problem.nodes, problem.level) == (code, ["x0_item"], "error")
    assert words in problem.message and "0 points" in problem.message
    assert problem.blocking is False


def test_an_unlinked_node_links_when_the_document_is_made_and_not_before(tournament, league):
    graph = adopt.adopt(site_graph(role(site_type("poster")), prefix="x"), league)
    assert adopt.link_templates(graph, league) == graph

    document = add_document(league, tournament_type(tournament, "poster"))
    linked = adopt.link_templates(graph, league)

    assert picks(linked) == [f"document:{document.pk}"]
    assert f"document_{document.pk}_trim" in [n["id"] for n in linked["nodes"]]
    assert templates.template_problems(linked, league) == []


def test_two_nodes_naming_one_template_are_both_unlinked_even_with_its_document(tournament, league):
    add_document(league, tournament_type(tournament, "poster"))
    graph = site_graph(role(site_type("poster")), role(site_type("poster")), prefix="x")

    adopted = adopt.adopt(graph, league)

    assert [p.code for p in templates.template_problems(adopted, league)] == ["template-twice"] * 2


def test_an_interview_node_takes_the_interview_made_from_its_template(tournament, league):
    site = InterviewTemplateFactory(tournament=None)
    [copy] = copy_interview_template(tournament, [site])
    interview = InterviewFactory(league=league, template=copy)
    InterviewFactory(league=league, name="Other")

    adopted = adopt.adopt(site_graph(role(site, INTERVIEW)), league)

    assert f"interview:{interview.pk}" in picks(adopted)


def test_the_picker_lists_the_site_templates_for_the_graphs_sport(tournament):
    soccer = DocumentTypeFactory(name="Soccer poster", audience="soccer")
    shared = DocumentTypeFactory(name="Shared form", audience="", year=None)
    DocumentTypeFactory(name="Rescue poster", audience="rescue")
    copy_to_tournament([soccer], tournament)  # a tournament's copy is not a library template
    interview = InterviewTemplateFactory(
        tournament=None, name="Soccer interview", audience="soccer"
    )
    row = ScoringGraph(league_kind="soccer_infrared", year=2026, name="G")
    graph = site_graph(role(soccer))
    node = graph["nodes"][0]

    options = labels(templates.library_choices(row, node, graph))

    assert {k: v for k, v in options.items() if TEMPLATE_ROLE.match(k)} == {
        role(shared): "Shared form",
        role(soccer): "Soccer poster (2026)",
        role(interview, INTERVIEW): "Soccer interview",
    }
    assert "document#1" in options


def test_a_pick_names_the_node_after_the_template():
    template = DocumentTypeFactory(name="Poster")
    graph = site_graph("document#1", prefix="doc")
    node = graph["nodes"][0]
    before = {**node, "settings": dict(node["settings"])}
    node["settings"]["part"] = role(template)

    templates.apply_library_pick(node, graph, before)

    assert node["label"] == "Poster"


def test_a_node_with_hand_filled_text_or_a_deleted_template_is_flagged_and_a_position_is_not():
    gone = DocumentTypeFactory()
    kept = DocumentTypeFactory()
    gone.delete()
    graph = site_graph(
        "document#2", role(gone), role(kept), "Poster of the year", role(kept), prefix="n"
    )

    problems = templates.library_problems(graph)

    # The text and the deleted template; the two nodes on one template; a position is fine.
    assert sorted(p.nodes for p in problems) == [["n1_item"], ["n2_item", "n4_item"], ["n3_item"]]
