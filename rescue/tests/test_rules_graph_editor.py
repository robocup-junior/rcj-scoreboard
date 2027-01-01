"""The rule graph editor's actions: check, apply, connect, save, try, and what a hand-made POST may
not do. What a node computes is tested in the evaluator."""

import copy
import json
from unittest import mock

import pytest
from django.urls import reverse

from core import archive
from core.rule_graph import editor_forms, model
from core.rule_graph.check import check
from core.rule_graph.model import content_hash
from rescue.rules import library, preview
from rescue.rules.models import RescueRuleSet
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.rules_helpers import (
    build_editor,
    editor,
    post,
    scored_run,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_editor)


def _small():
    b = GraphBuilder("line", "Small")
    b.add("five", "number", "Five", value="")
    b.add("rd", "round", "Whole")
    b.add("tiles", "list", "Tiles", fields=[{"key": "n", "label": "Tiles", "kind": "number"}])
    b.link("five.value", "rd.in")
    return b


GARBLED = [
    "",
    "{",
    {"format": "rcj-rule-graph", "version": 9},
    {"format": "rcj-rule-graph", "version": 1, "nodes": [{"id": []}], "links": []},
    {
        "format": "rcj-rule-graph",
        "version": 1,
        "nodes": [],
        "links": [],
        "deep": json.loads("[" * 200 + "]" * 200),
    },
]


def test_apply_refuses_a_bad_number_at_its_field_and_stores_the_normalised_one(client, world):
    _stage, _rule_set, url, _ = editor(client, world)
    b = _small()
    refused = post(
        client,
        url,
        b.graph,
        "apply",
        node="five",
        values=json.dumps({"label": "Five", "value": "x"}),
    ).json()
    assert refused["ok"] is False and list(refused["errors"]) == ["value"]
    accepted = post(
        client,
        url,
        b.graph,
        "apply",
        node="five",
        values=json.dumps({"label": "Boost", "value": "1.40"}),
    ).json()
    assert accepted["ok"] is True
    assert accepted["item"]["settings"]["value"] == "1.4"
    assert accepted["item"]["label"] == "Boost" and accepted["item"]["id"] == "five"
    for value in ("5", 5):  # a whole number stays "5"
        done = post(
            client, url, b.graph, "apply", node="five", values=json.dumps({"value": value})
        ).json()
        assert done["item"]["settings"]["value"] == "5"


def test_apply_reads_a_compare_op_and_lookup_rows_and_refuses_an_empty_lookup(client, world):
    _stage, _rule_set, url, _ = editor(client, world)
    b = _small()
    b.add("cmp", "compare", "Is it", op="gt")
    b.add("lk", "lookup", "Points", values=[5, 3])

    def apply(node, values):
        return post(client, url, b.graph, "apply", node=node, values=json.dumps(values)).json()

    assert apply("cmp", {"op": "lte"})["item"]["settings"]["op"] == "lte"
    assert list(apply("cmp", {"op": "bigger"})["errors"]) == ["op"]
    added = apply("lk", {"values": [{"value": "5"}, {"value": "3"}, {"value": "1.50"}]})
    assert added["item"]["settings"]["values"] == [5, 3, "1.5"]
    removed = apply("lk", {"values": [{"value": "5"}]})
    assert removed["item"]["settings"]["values"] == [5]
    refused = apply("lk", {"values": []})
    assert refused["ok"] is False and "at least one" in refused["errors"]["values"]
    link = post(client, url, b.graph, "apply", link="l1", values=json.dumps({"label": "x"})).json()
    assert link["ok"] and link["item"]["settings"] == {"label": "x"}


def test_only_a_calculating_node_asks_to_display_its_score_and_saving_the_tick_is_no_new_rules(
    client, world
):
    _stage, rule_set, url, graph = editor(client, world)
    for node, asks in (("add", True), ("bonus", False), ("whole", False), ("final", False)):
        html = post(client, url, graph, "node_form", node=node).content.decode()
        assert (model.SHOW in html) is asks, node
    values = json.dumps({model.SHOW: True})
    item = post(client, url, graph, "apply", node="add", values=values).json()["item"]
    graph["nodes"] = [item if n["id"] == "add" else n for n in graph["nodes"]]
    version = rule_set.current_version()
    opened_with = client.get(url).context["base_hash"]
    saved_at = rule_set.updated_at
    assert post(client, url, graph, "save", base_hash=opened_with).status_code == 302
    rule_set.refresh_from_db()
    assert rule_set.updated_at == saved_at  # an open judge designer can still save
    assert model.shown_nodes(rule_set.definition) == {"add"}
    assert rule_set.current_version() == version
    # a page opened before the tick would undo it: refused
    assert post(client, url, graph, "save", base_hash=opened_with).status_code == 409


def test_try_scores_a_run_under_the_draft_and_hides_the_run_number(client, world):
    stage, rule_set, url, graph = editor(client, world)
    run = scored_run(stage)
    set_node(graph, "bonus", value="9")
    resp = post(client, url, graph, "try", try_run=str(run.pk))
    assert resp.status_code == 200
    assert f"<strong>{run.score + 4}</strong>" in resp.content.decode()
    label = dict(preview.run_choices(rule_set))[str(run.pk)]
    assert f"#{run.pk}" not in label
    assert post(client, url, graph, "try", try_run="abc").status_code == 200  # a blank run


def test_try_with_a_graph_that_cannot_score_says_so_and_scores_nothing(client, world):
    _stage, _rule_set, url, graph = editor(client, world)
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "whole"]
    resp = post(client, url, graph, "try", try_run="")
    assert resp.status_code == 400 and "Score with these changes" not in resp.content.decode()


def test_a_rule_set_in_the_old_format_opens_an_empty_graph_with_a_notice(client, world):
    _stage, rule_set, url, _ = editor(client, world)
    rule_set.definition = {"schema": 1, "elements": [], "bonuses": [], "multipliers": []}
    rule_set.save()
    resp = client.get(url)
    page = resp.content.decode()
    assert resp.status_code == 200 and "old format" in page
    shown = json.loads(resp.context["graph_text"])
    assert [n["type"] for n in shown["nodes"]] == ["final"] and shown["league"] == "line"
    # Building something and saving replaces the old rules.
    b = GraphBuilder("line", "New")
    b.add("fx", "number", value="1")
    b.link("fx.value", "final.score")
    assert post(client, url, b.graph, "save").status_code == 302
    rule_set.refresh_from_db()
    assert model.is_graph(rule_set.definition)


def test_a_graph_built_in_the_editor_is_saved_as_posted(client, world):
    _stage, rule_set, url, _ = editor(client, world)
    b = GraphBuilder("line", "Plain")
    b.add("each", "number", "Each", value="2.50")
    b.add("whole", "round")
    b.link("each.value", "whole.in")
    b.link("whole.out", "final.score")
    assert post(client, url, b.graph, "check").json()["summaries"]["each"] == "2.5"
    assert post(client, url, b.graph, "save").status_code == 302
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "each")["settings"]["value"] == "2.50"  # as posted


ACTIONS = ("check", "save", "try", "apply", "connect", "node_form", "link_form")


def _node(i):
    return {"id": f"n{i}", "type": "number", "label": "N", "settings": {"value": "1"}}


def _oversized():
    nodes = [_node(i) for i in range(5000)]
    huge = {
        "id": "big",
        "type": "list",
        "label": "Big",
        "settings": {"fields": [{"key": f"k{i}", "kind": "number"} for i in range(30000)]},
    }
    links = [
        {"id": f"l{i}", "type": "number", "from": {"node": "a", "port": "b"},
         "to": {"node": "c", "port": "d"}}
        for i in range(1500)
    ]  # fmt: skip
    base = {"format": model.FORMAT, "version": model.VERSION, "name": "x", "league": "line"}
    return {
        "5000 nodes": {**base, "nodes": nodes, "links": []},
        "30000 fields": {**base, "nodes": [huge], "links": []},
        "1500 links": {**base, "nodes": [], "links": links},
    }


def test_an_oversized_post_is_refused_before_any_parse_work(client, world):
    _stage, _rule_set, url, _graph = editor(client, world)
    real = model.read

    def guarded(definition):
        # the page re-drawn after a refusal reads the stored rules; the posted graph is the big one
        assert len(definition["nodes"]) < 1000 and len(definition["links"]) < 1000, "parsed"
        return real(definition)

    with (
        mock.patch.object(model, "read", side_effect=guarded),
        mock.patch("core.rule_graph.dryrun.analyse", side_effect=lambda g: (guarded(g) and [], [])),
    ):
        for which, graph in _oversized().items():
            for action in ("check", "save"):
                resp = post(client, url, graph, action)
                assert resp.status_code == 400, (which, action)


def test_a_non_finite_number_in_a_post_is_refused_and_nothing_is_stored(client, world):
    _stage, rule_set, url, graph = editor(client, world)
    graph["nodes"].append(
        {"id": "cap", "type": "capped", "label": "Cap", "settings": {"max": 0}, "binds": ""}
    )
    before = rule_set.definition
    for constant in ("NaN", "-Infinity"):  # "Infinity" reads the same way
        raw = json.dumps(graph).replace('"max": 0', f'"max": {constant}')
        assert constant in raw
        for action in ("check", "save"):
            resp = post(client, url, raw, action)
            assert resp.status_code == 400 and b"could not be read" in resp.content, constant
    rule_set.refresh_from_db()
    assert rule_set.definition == before


HUGE = 10**400


def _with_infinity(graph, where, sign):
    """The posted text of ``graph`` whose last node holds ``1e400`` (``-1e400``) at ``where``."""
    node = graph["nodes"][-1]
    if where == "pos":
        node["pos"] = {"x": "@@", "y": 0}
    elif where == "settings":
        node["settings"]["unknown"] = "@@"
    else:
        node["type"] = "list"
        node["settings"] = {"fields": [{"key": "f", "kind": "count", where: "@@"}]}
    return json.dumps(graph).replace('"@@"', f"{sign}1e400")


def test_1e400_anywhere_is_refused_as_unreadable_and_stores_nothing(client, world):
    _stage, rule_set, url, graph = editor(client, world)
    before = rule_set.definition
    graph["nodes"].append(
        {"id": "x", "type": "count", "label": "X", "settings": {}, "binds": "", "pos": {}}
    )
    for where, sign in (("pos", ""), ("settings", "-"), ("max", "-")):  # "min" reads like "max"
        for action in ("check", "save", "try"):
            resp = post(client, url, _with_infinity(graph, where, sign), action)
            assert resp.status_code == 400, (where, action)
            assert "could not be read" in resp.content.decode()
    rule_set.refresh_from_db()
    assert rule_set.definition == before


def _library_editor(client, django_user_model):
    library.load_bundled()
    row = RescueRuleSet.objects.filter(tournament__isnull=True).first()
    client.force_login(django_user_model.objects.create_superuser("root@example.com", "pw"))
    return row, reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})


def test_the_second_of_two_library_saves_is_refused_as_stale(client, django_user_model):
    row, url = _library_editor(client, django_user_model)
    opened_with = content_hash(row.definition)
    first, second = copy.deepcopy(row.definition), copy.deepcopy(row.definition)
    first["name"] = "First"
    second["name"] = "Second"
    assert (
        post(client, url, first, "save", base_hash=opened_with).status_code == 302
    )  # the first lands
    refused = post(client, url, second, "save", base_hash=opened_with)  # opened before it
    assert refused.status_code == 409 and b"data-stale-reload" in refused.content
    assert json.loads(refused.context["graph_text"])["name"] == "Second"
    row.refresh_from_db()
    assert row.definition["name"] == "First"


def _ports_past_the_limit(wired_to_both):
    """A List of MAX_BLOCKS + 3 yes / no fields and two And nodes; the first MAX_BLOCKS fields are
    unwired, the last three are wired to the first And (and the second too if ``wired_to_both``)."""
    b = GraphBuilder("line", "Past")
    keys = [f"f{i:02}" for i in range(editor_forms.MAX_BLOCKS + 3)]
    b.add("l", "list", fields=[{"key": k, "label": k, "kind": "tick"} for k in keys])
    b.add("and0", "and")
    b.add("and1", "and")
    for k in keys[-3:]:
        b.link(f"l.{k}", "and0.inputs")
        if wired_to_both:
            b.link(f"l.{k}", "and1.inputs")
    return b.graph


@pytest.mark.parametrize(("both", "left_out"), [(True, 0), (False, 3)])
def test_the_ports_past_the_limit_are_counted_only_when_they_still_have_something_to_connect(
    both, left_out
):
    graph = _ports_past_the_limit(both)
    popup = editor_forms.connect_popup(model.node(graph, "l"), graph)
    assert len(popup["targets"]) == editor_forms.MAX_BLOCKS
    assert popup["more_target_ports"] == left_out


def test_the_connect_popup_says_how_full_each_port_is_and_leaves_out_the_full_ones():
    b = GraphBuilder("line", "Full")
    b.add("one", "number", value="1")
    b.add("two", "number", value="2")
    b.add("plus", "add")
    b.add("minus", "subtract")
    b.link("one.value", "plus.terms")
    b.link("two.value", "minus.a")
    graph = b.graph
    plus = {
        t["port"].id: t["state"]
        for t in editor_forms.connect_popup(model.node(graph, "plus"), graph)["targets"]
    }
    assert plus["terms"] == "terms, 1 linked, no limit"
    one = {
        t["port"].id: t["state"]
        for t in editor_forms.connect_popup(model.node(graph, "one"), graph)["targets"]
    }
    assert one == {"value": "Number, output, 1 link"}
    minus = {
        t["port"].id
        for t in editor_forms.connect_popup(model.node(graph, "minus"), graph)["targets"]
    }
    assert minus == {"b", "out"}  # "a" is full


def test_the_node_popup_shows_the_problem_of_a_port_that_needs_a_link():
    b = GraphBuilder("line", "Loose")
    b.add("plus", "add")
    graph = b.graph
    popup = editor_forms.node_popup(model.node(graph, "plus"), graph, check(graph))
    assert any("needs a link" in p.message for p in popup["errors"])


def test_only_save_and_try_take_the_tournament_lock(client, world):
    _stage, _rule_set, url, graph = editor(client, world)
    with mock.patch("core.mixins.lock_tournament", wraps=archive.lock_tournament) as lock:
        for action, extra in (
            ("check", {}),
            ("node_form", {"node": "final"}),
            ("link_form", {"link": "l1"}),
            ("connect", {"from_node": "a", "from_port": "b", "to_node": "c", "to_port": "d"}),
        ):
            post(client, url, graph, action, **extra)
        assert lock.call_count == 0
        post(client, url, graph, "save")
        post(client, url, graph, "try", try_run="")
        assert lock.call_count == 2
