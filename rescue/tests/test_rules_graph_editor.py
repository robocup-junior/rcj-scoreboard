"""The rule graph editor's actions: check, apply, connect, save, try, and what a hand-made POST may
not do. What a node computes is tested in the evaluator."""

import copy
import json
from unittest import mock

import pytest
from django.urls import reverse

from core import archive
from core.rule_graph import editor_forms, model
from core.rule_graph.catalogue import NODE_TYPES, can_connect, ports_of
from core.rule_graph.check import check
from core.rule_graph.editor_forms import _targets
from core.rule_graph.model import content_hash
from core.rule_graph.units import INT_MAX
from rescue.rules import library, preview
from rescue.rules.models import RescueRuleSet
from rescue.rules.views import LibraryEditView
from rescue.tests.graph_builder import GraphBuilder, new_node, set_node
from rescue.tests.rules_helpers import (
    build_editor,
    edit_url,
    editor,
    host_client,
    post,
    scored_run,
    small_rules,
)
from rescue.tests.views_helpers import _run_stage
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


@pytest.mark.sweep
def test_save_stores_a_valid_graph_and_refuses_an_invalid_one_with_the_problem_named(client, world):
    _stage, rule_set, url, graph = editor(client, world)
    set_node(graph, "bonus", value="9")
    assert post(client, url, graph, "save").status_code == 302
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "bonus")["settings"]["value"] == "9"

    broken = copy.deepcopy(graph)
    broken["links"] = [
        link for link in broken["links"] if link["to"] != {"node": "final", "port": "score"}
    ]
    resp = post(client, url, broken, "save")
    assert resp.status_code == 400
    assert "needs-input" in {p["code"] for p in resp.context["problems"]}
    rule_set.refresh_from_db()
    assert any(
        link["to"] == {"node": "final", "port": "score"} for link in rule_set.definition["links"]
    )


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


@pytest.mark.sweep
def test_a_garbled_graph_is_a_400_with_a_sentence_and_nothing_is_stored(client, world):
    """One stage, every garbled text through every action: each is a 400 that says why."""
    _stage, rule_set, url, _graph = editor(client, world)
    stored = copy.deepcopy(rule_set.definition)
    for garbled in GARBLED:
        for action in ("save", "try", "check", "node_form", "link_form", "apply", "connect"):
            resp = post(client, url, garbled, action)
            assert resp.status_code == 400, (garbled, action)
            assert resp.content.strip(), (garbled, action)
        page = post(client, url, garbled, "save").content.decode()
        assert "Not saved" in page and "<li>" in page
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


@pytest.mark.sweep
@pytest.mark.parametrize(
    "garbled",
    [
        "[]",
        {"format": "rcj-rule-graph", "version": 1, "nodes": "x", "links": []},
        {"format": "rcj-rule-graph", "version": 1, "nodes": [{"id": "a", "type": 1}], "links": []},
        {
            "format": "rcj-rule-graph",
            "version": 1,
            "nodes": [],
            "links": [{"id": "l", "from": "a", "to": "b"}],
        },
        {
            "format": "rcj-rule-graph",
            "version": 1,
            "league": "line",
            "nodes": [{"junk": i} for i in range(5000)],
            "links": [],
        },
    ],
    ids=["list", "nodes-string", "type-int", "link-str", "noise"],
)
def test_more_garbled_graphs_are_a_400_with_a_sentence_and_nothing_is_stored(client, garbled):
    _stage, rule_set, url, _graph = editor(client)
    stored = copy.deepcopy(rule_set.definition)
    for action in ("save", "try", "check", "node_form", "link_form", "apply", "connect"):
        resp = post(client, url, garbled, action)
        assert resp.status_code == 400 and resp.content.strip(), action
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


@pytest.mark.sweep
@pytest.mark.parametrize("version", [2])
def test_a_post_of_another_old_version_is_refused(client, version):
    _stage, _rule_set, url, _graph = editor(client)
    old = small_rules()
    old["version"] = version
    for action in ACTIONS:
        assert post(client, url, old, action).status_code == 400, action


@pytest.mark.sweep
def test_check_returns_problems_ports_and_summaries_and_stores_nothing(client, world):
    _stage, rule_set, url, graph = editor(client, world)
    stored = copy.deepcopy(rule_set.definition)
    graph["links"] = [link for link in graph["links"] if link["to"]["node"] != "add"]
    resp = post(client, url, graph, "check")
    data = resp.json()
    assert resp.status_code == 200
    assert "needs-input" in {p["code"] for p in data["problems"]}
    assert {q["id"] for q in data["ports"]["final"]} == {"score", "raw", "time"}
    assert data["summaries"]["bonus"] == "5" and "final" not in data["summaries"]
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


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


@pytest.mark.sweep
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
    assert post(client, url, graph, "save", base_hash=opened_with).status_code == 302
    rule_set.refresh_from_db()
    assert model.shown_nodes(rule_set.definition) == {"add"}
    assert rule_set.current_version() == version
    # a page opened before the tick would undo it: refused
    assert post(client, url, graph, "save", base_hash=opened_with).status_code == 409


def test_connect_refuses_a_loop_with_the_reason(client, world):
    _stage, _rule_set, url, _ = editor(client, world)
    b = GraphBuilder("line", "Loop")
    b.add("a", "add")
    b.add("b", "add")
    b.link("a.out", "b.terms")
    loop = post(
        client,
        url,
        b.graph,
        "connect",
        from_node="b",
        from_port="out",
        to_node="a",
        to_port="terms",
    ).json()
    assert loop["ok"] is False and "loop" in loop["reason"]
    fine = post(
        client,
        url,
        b.graph,
        "connect",
        from_node="b",
        from_port="out",
        to_node="final",
        to_port="score",
    ).json()
    assert fine == {"ok": True, "reason": ""}


@pytest.mark.sweep
def test_a_copy_of_another_leagues_rules_cannot_be_opened_from_this_stage(client, world):
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    maze = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Maze 2027")], tournament
    )[0]
    host_client(client, tournament)
    assert client.get(edit_url(stage, maze)).status_code == 404
    assert post(client, edit_url(stage, maze), "{}", "check").status_code == 404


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


@pytest.mark.sweep
def test_a_post_that_is_not_the_current_version_is_refused(client, world):
    _stage, rule_set, url, _graph = editor(client, world)
    before = rule_set.definition
    for version in (1, model.VERSION - 1, model.VERSION + 1, None):
        old = small_rules()
        if version is None:
            del old["version"]
        else:
            old["version"] = version
        for action in ACTIONS:
            resp = post(client, url, old, action)
            assert resp.status_code == 400, (version, action)
            page = resp.content.decode()
            assert f"works on version {model.VERSION} rule graphs" in page, (version, action)
    rule_set.refresh_from_db()
    assert rule_set.definition == before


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


@pytest.mark.sweep
@pytest.mark.parametrize(("kind", "key"), [("count", "max"), ("time", "limit")])
def test_a_400_digit_number_is_refused_cleanly_by_check_save_and_apply(client, world, kind, key):
    _stage, rule_set, url, graph = editor(client, world)
    before = rule_set.definition
    graph["nodes"].append(
        {"id": "big", "type": kind, "label": "Big", "settings": {key: HUGE}, "binds": ""}
    )
    checked = post(client, url, graph, "check")
    assert checked.status_code == 200
    assert any(
        p["field"] == key and "must be between" in p["message"] for p in checked.json()["problems"]
    )
    saved = post(client, url, graph, "save")
    assert saved.status_code == 400 and "must be between" in saved.content.decode()
    rule_set.refresh_from_db()
    assert rule_set.definition == before
    for typed in (str(HUGE), "9" * 5000):
        applied = post(
            client, url, graph, "apply", node="big", values=json.dumps({key: typed})
        ).json()
        assert applied["ok"] is False and list(applied["errors"]) == [key]
        assert str(INT_MAX) in applied["errors"][key]
    # the pop-up of the node that holds it still opens
    assert post(client, url, graph, "node_form", node="big").status_code == 200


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


def _huge_list(fields, options):
    """A List of ``fields`` choice fields with ``options`` options each (``fields x options`` yes / no
    outputs), three And nodes to wire them into, and a Count yes."""
    b = GraphBuilder("line", "Huge")
    rows = [
        {
            "key": f"f{i}",
            "label": f"F{i}",
            "kind": "choice",
            "options": [{"key": f"o{j}", "label": f"O{j}"} for j in range(options)],
        }
        for i in range(fields)
    ]
    b.add("l", "list", fields=rows)
    for i in range(3):
        b.add(f"and{i}", "and")
    b.add("sum", "count_yes")
    return b.graph


@pytest.mark.sweep
@pytest.mark.parametrize(("fields", "options"), [(20, 1000)])
def test_the_connect_popup_builds_each_nodes_ports_once_and_lists_a_bounded_number_of_targets(
    fields, options
):
    graph = _huge_list(fields, options)
    count = len(graph["nodes"])
    for node_id in ("l", "and1"):
        with (
            mock.patch.object(editor_forms, "ports_of", wraps=editor_forms.ports_of) as forms_ports,
            mock.patch("core.rule_graph.catalogue.ports_of") as other_ports,
            mock.patch("core.rule_graph.catalogue.can_connect") as connect,
        ):
            other_ports.side_effect = AssertionError("rebuilt a node's ports")
            popup = editor_forms.connect_popup(model.node(graph, node_id), graph)
        assert forms_ports.call_count <= count, node_id  # once per node, however many ports it has
        assert connect.call_count == 0
        assert len(popup["targets"]) <= editor_forms.MAX_BLOCKS
        assert all(len(b["choices"]) <= editor_forms.MAX_CHOICES for b in popup["targets"])
    # the List's outputs: only some get a pick list, the rest are counted
    list_popup = editor_forms.connect_popup(model.node(graph, "l"), graph)
    assert len(list_popup["targets"]) == editor_forms.MAX_BLOCKS
    assert list_popup["more_target_ports"] == fields * options - editor_forms.MAX_BLOCKS
    # an And node's input lists the List's outputs: the first 1000 and a count of the rest
    popup = editor_forms.connect_popup(model.node(graph, "and1"), graph)
    (block,) = [
        b for b in popup["targets"] if b["direction"] == "from" and b["port"].id == "inputs"
    ]
    assert len(block["choices"]) == editor_forms.MAX_CHOICES
    assert block["more"] == fields * options + 2 - editor_forms.MAX_CHOICES  # +2: the other Ands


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


@pytest.mark.sweep
def test_a_library_save_compares_the_hash_on_the_row_it_locked(client, django_user_model):
    row, url = _library_editor(client, django_user_model)
    opened_with = content_hash(row.definition)
    read_before = RescueRuleSet.objects.get(pk=row.pk)  # what the request loaded ...
    theirs = copy.deepcopy(row.definition)
    theirs["name"] = "Theirs"
    row.definition = theirs  # ... before another Save landed
    row.save()
    mine = copy.deepcopy(row.definition)
    mine["name"] = "Mine"
    manager = type(RescueRuleSet.objects)
    real = manager.select_for_update
    with (
        mock.patch.object(LibraryEditView, "rule_set", return_value=read_before),
        mock.patch.object(manager, "select_for_update", autospec=True, side_effect=real) as lock,
    ):
        resp = post(client, url, mine, "save", base_hash=opened_with)
    assert lock.called
    assert resp.status_code == 409 and resp.context["base_hash"] == opened_with
    row.refresh_from_db()
    assert row.definition["name"] == "Theirs"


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


def _big_graph(n):
    """A chain of ``n - 3`` nodes ending in the final, plus a loose input and a loose sum."""
    b = GraphBuilder("line", "Big")
    b.add("c0", "count", min=0)
    previous = "c0.count"
    for i in range(2, n - 3):
        b.add(f"s{i}", "add")
        b.link(previous, f"s{i}.terms")
        previous = f"s{i}.out"
    b.link(previous, "final.score")
    b.add("loose_in", "count", min=0)
    b.add("loose_out", "add")
    return b.graph


def _offered(graph, node_id):
    node = model.node(graph, node_id)
    return {
        (block["port"].id, value)
        for block in _targets(node, graph)
        for value, _label in block["choices"]
    }


def _by_can_connect(graph, node_id):
    node = model.node(graph, node_id)
    found = set()
    for port in ports_of(node):
        for other in graph["nodes"]:
            for far in ports_of(other):
                if far.dir == port.dir:
                    continue
                args = (
                    (node_id, port.id, other["id"], far.id)
                    if port.dir == "out"
                    else (other["id"], far.id, node_id, port.id)
                )
                if can_connect(graph, *args)[0]:
                    found.add((port.id, f"{other['id']}/{far.id}"))
    return found


@pytest.mark.sweep
def test_the_fast_connect_list_equals_what_can_connect_says_for_every_pair():
    graph = _big_graph(12)
    for extra in NODE_TYPES:
        if extra != "final":
            graph["nodes"].append(new_node(extra, f"x_{extra}"))
    model.node(graph, "x_list")["settings"]["fields"] = [
        {"key": "ok", "kind": "tick"},
        {"key": "n", "kind": "number"},
        {"key": "z", "kind": "choice", "options": [{"key": "a"}, {"key": "b"}]},
    ]
    for node_id in [n["id"] for n in graph["nodes"]]:
        assert _offered(graph, node_id) == _by_can_connect(graph, node_id), node_id


def test_only_save_and_try_take_the_tournament_lock(client, world):
    _stage, _rule_set, url, graph = editor(client, world)
    with mock.patch("core.archive_views.lock_tournament", wraps=archive.lock_tournament) as lock:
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


@pytest.mark.sweep
def test_the_page_holds_the_stored_hash_and_a_save_after_another_editors_is_refused(client, world):
    _stage, rule_set, url, graph = editor(client, world)
    page = client.get(url).content.decode()
    shown = rule_set.definition
    assert f'name="base_hash" value="{content_hash(shown)}"' in page
    mine = copy.deepcopy(graph)
    set_node(mine, "bonus", value="9")
    theirs = copy.deepcopy(graph)
    set_node(theirs, "bonus", value="7")
    assert post(client, url, theirs, "save").status_code == 302  # the other editor saved first
    opened_with = content_hash(shown)
    for extra in ({"base_hash": opened_with}, {"base_hash": ""}):
        resp = post(client, url, mine, "save", **extra)
        assert resp.status_code == 409
    resp = client.post(url, {"action": "save", "graph": json.dumps(mine)})  # no field: refused too
    assert resp.status_code == 409
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "bonus")["settings"]["value"] == "7"
    assert post(client, url, mine, "save").status_code == 302  # reloaded: the new hash works


@pytest.mark.sweep
def test_a_save_after_try_is_still_refused_when_someone_else_saved_in_between(client, world):
    _stage, rule_set, url, graph = editor(client, world)
    opened_with = content_hash(rule_set.definition)  # editor A opens the page
    theirs = copy.deepcopy(graph)
    set_node(theirs, "bonus", value="7")
    assert post(client, url, theirs, "save").status_code == 302  # editor B saves
    mine = copy.deepcopy(graph)
    set_node(mine, "bonus", value="9")
    tried = post(client, url, mine, "try", try_run="", base_hash=opened_with)
    assert tried.status_code == 200 and tried.context["base_hash"] == opened_with
    assert f'name="base_hash" value="{opened_with}"' in tried.content.decode()
    refused = post(client, url, mine, "save", base_hash=tried.context["base_hash"])
    assert refused.status_code == 409
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "bonus")["settings"]["value"] == "7"
    broken = copy.deepcopy(mine)
    set_node(broken, "bonus", value="not a number")  # a Try that cannot run keeps it too
    failed = post(client, url, broken, "try", try_run="", base_hash=opened_with)
    assert failed.status_code == 400 and failed.context["base_hash"] == opened_with
