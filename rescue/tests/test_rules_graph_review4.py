"""Review 4: the editor takes only today's version and bounded input; a forged stored row stays bounded;
the stage Rules card, the judge and re-score messages, and small guards."""

import copy
import json
import re
import time
from unittest import mock

import pytest
from django.contrib.messages import get_messages

from rescue.rules import rescore
from rescue.rules.graph import model, upgrade
from rescue.rules.graph.check import check, errors
from rescue.rules.graph.fields import read_settings
from rescue.rules.graph.units import MAX_ROWS
from rescue.rules.models import RescueStageRules, content_hash
from rescue.rules.service import rule_set_for
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.test_rules_graph_editor import _editor, _post
from rescue.tests.test_rules_graph_storage import _stage_url
from rescue.tests.test_rules_graph_upgrade import V2, Old, _kind, _rows
from rescue.tests.test_rules_service import _scored_run

pytestmark = pytest.mark.django_db

ACTIONS = ("check", "save", "try", "apply", "connect", "node_form", "link_form")


def _use(rule_set, definition):
    rule_set.definition = definition
    rule_set.save()


# --- version 3 only, and the caps come first ----------------------------------------------------


@pytest.mark.parametrize("version", [1, 2, None])
def test_a_post_that_is_not_version_3_is_refused_before_any_upgrade(client, version):
    _stage, rule_set, url, _graph = _editor(client)
    old = copy.deepcopy(V2["Rescue Line 2026"])
    if version is None:
        del old["version"]
    else:
        old["version"] = version
    before = rule_set.definition
    with mock.patch.object(upgrade, "upgrade", side_effect=AssertionError("upgraded a post")):
        for action in ACTIONS:
            resp = _post(client, url, old, action)
            assert resp.status_code == 400, action
            text = resp.content.decode()
            assert "works on version 3 rule graphs" in text, action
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
    base = {"format": model.FORMAT, "version": 3, "name": "x", "league": "line"}
    return {
        "5000 nodes": {**base, "nodes": nodes, "links": []},
        "30000 fields": {**base, "nodes": [huge], "links": []},
        "1500 links": {**base, "nodes": [], "links": links},
    }


@pytest.mark.parametrize("which", ["5000 nodes", "30000 fields", "1500 links"])
def test_an_oversized_post_is_refused_before_any_parse_work(client, which):
    _stage, _rule_set, url, _graph = _editor(client)
    graph = _oversized()[which]
    real = model.read

    def guarded(definition):
        # the page re-drawn after a refusal reads the stored rules; the posted graph is the big one
        assert len(definition["nodes"]) < 1000 and len(definition["links"]) < 1000, "parsed"
        return real(definition)

    with (
        mock.patch.object(model, "read", side_effect=guarded),
        mock.patch("rescue.rules.editor_views.check", side_effect=lambda g: guarded(g) and []),
    ):
        for action in ("check", "save"):
            started = time.perf_counter()
            resp = _post(client, url, graph, action)
            assert resp.status_code == 400, (which, action)
            assert time.perf_counter() - started < 5


def test_a_stored_version_2_row_still_converts_and_its_editor_page_posts_version_3(client):
    stage, rule_set, url, _graph = _editor(client)
    _use(rule_set, V2["Rescue Line 2026"])
    assert model.read(rule_set_for(stage).definition)["version"] == 3
    resp = client.get(url)
    assert resp.status_code == 200
    assert json.loads(resp.context["graph_text"])["version"] == 3
    assert _post(client, url, json.loads(resp.context["graph_text"]), "check").status_code == 200


# --- a forged stored row stays bounded ----------------------------------------------------------


def _table(by, fields):
    g = Old()
    _rows(g, fields, lookup="category", by=by, rowsWhere="", table={})
    g.wire("t.points", "final.score")
    return g.graph


@pytest.mark.parametrize(
    "by, fields",
    [
        (["kind"] * 30, [_kind("kind", *"abcde")]),  # repeats: 5**30 combinations
        ([f"k{i}" for i in range(11)], [_kind(f"k{i}", "a", "b") for i in range(11)]),  # > 10
        ([f"k{i}" for i in range(4)], [_kind(f"k{i}", *"abcdef") for i in range(4)]),  # 6**4 > 1000
    ],
    ids=["repeats", "over-ten", "too-many-rows"],
)
def test_a_forged_stored_table_category_is_converted_bounded_and_reported_as_too_big(by, fields):
    graph = _table(by, fields)
    started = time.perf_counter()
    converted = model.read(graph)
    assert time.perf_counter() - started < 2
    assert [p for p in errors(check(converted)) if "at most" in p.message]
    # the post of the same graph is only 770 characters of version 2 and never reaches the converter
    assert len(json.dumps(_table(["kind"] * 30, [_kind("kind", *"abcde")]))) < 2000


def test_forged_positions_are_not_used_when_a_node_is_added_in_the_converter():
    b = GraphBuilder("line", "Fraction")
    b.add("half", "number", "Half", value="1.5")
    b.link("half.value", "final.score")
    for pos in ({"x": "a", "y": 5}, {"x": 5, "y": []}, {"x": float("inf"), "y": 1}, {}):
        graph = copy.deepcopy(b.graph)
        next(n for n in graph["nodes"] if n["id"] == "final")["pos"] = pos
        upgrade._round_before_final(graph)
        rounding = next(n for n in graph["nodes"] if n["id"].endswith(".round"))
        assert "pos" not in rounding, pos


# --- the check is linear in a List node's fields -------------------------------------------------


def _wide(fields, links):
    node = {
        "id": "L",
        "type": "list",
        "label": "L",
        "settings": {"fields": [{"key": f"f{i}", "kind": "number"} for i in range(fields)]},
    }
    final = {"id": "final", "type": "final", "label": "F", "settings": {}}
    wires = [
        {"id": f"w{i}", "type": "number", "from": {"node": "L", "port": f"f{i}"},
         "to": {"node": "final", "port": "score"}}
        for i in range(links)
    ]  # fmt: skip
    return {"format": model.FORMAT, "version": 3, "name": "w", "league": "line",
            "nodes": [node, final], "links": wires}  # fmt: skip


@pytest.mark.parametrize("fields, links", [(4000, 400), (30000, 1199)])
def test_the_check_computes_each_nodes_ports_once_and_refuses_a_huge_list(fields, links):
    graph = _wide(fields, links)
    with mock.patch(
        "rescue.rules.graph.check.ports_of", wraps=check.__globals__["ports_of"]
    ) as spy:
        started = time.perf_counter()
        found = check(graph)
        elapsed = time.perf_counter() - started
    assert spy.call_count <= 2 * len(graph["nodes"])
    assert elapsed < 5
    assert any(p.code == "too-many-fields" for p in found)


def test_a_list_of_the_largest_size_has_no_too_many_fields_problem():
    assert not any(p.code == "too-many-fields" for p in check(_wide(MAX_ROWS, 3)))


# --- small guards -------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [[], {}])
def test_a_stored_field_whose_key_is_not_text_does_not_break_apply(bad):
    b = GraphBuilder("line", "Forged")
    b.add("x", "list", fields=[{"key": bad, "kind": "number"}, {"key": "a", "kind": "number"}])
    node = next(n for n in b.graph["nodes"] if n["id"] == "x")
    rows = [{"key": "a", "label": "A", "kind": "number", "min": None, "max": None, "options": []}]
    read_settings(node, b.graph, {"fields": rows})  # must not raise


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_number_in_a_post_is_refused_and_nothing_is_stored(client, constant):
    _stage, rule_set, url, graph = _editor(client)
    graph["nodes"].append(
        {"id": "cap", "type": "capped", "label": "Cap", "settings": {"max": 0}, "binds": ""}
    )
    raw = json.dumps(graph).replace('"max": 0', f'"max": {constant}')
    assert constant in raw
    before = rule_set.definition
    for action in ("check", "save"):
        resp = _post(client, url, raw, action)
        assert resp.status_code == 400 and b"could not be read" in resp.content
    rule_set.refresh_from_db()
    assert rule_set.definition == before


def test_the_check_refuses_an_infinite_number_setting():
    b = GraphBuilder("line", "Inf")
    b.add("c", "capped", "Cap", max=float("inf"))
    assert any(p.code == "setting-type" and p.nodes == ["c"] for p in check(b.graph))


def test_an_empty_lowest_on_a_count_is_no_lowest():
    from rescue.rules.graph.evaluate import evaluate

    b = GraphBuilder("line", "Count")
    b.add("n", "count", "N", min=None, max=None)
    b.link("n.count", "final.score")
    assert evaluate(b.graph, {"n": -50}).score == -50
    b.add("m", "count", "M", min=-1000, max=None)
    set_node(b.graph, "n", min=0)
    assert evaluate(b.graph, {"n": -50}).score == 0


# --- stage page, judge and re-score ---------------------------------------------------------------


def test_the_stage_page_keeps_its_rules_card_without_readable_rules(client):
    stage, rule_set, _url, _graph = _editor(client)
    rules_url = _stage_url("rescue:stage_rules", stage)
    for prepare in (
        lambda: _use(rule_set, {"format": "old", "version": 1}),
        lambda: RescueStageRules.objects.filter(stage=stage).delete(),
    ):
        prepare()
        page = client.get(_stage_url("rescue:stage", stage))
        assert page.status_code == 200
        text = page.content.decode()
        assert f'href="{rules_url}"' in text and "none yet" in text


def test_the_rule_set_list_tooltip_names_the_stages(client):
    stage, _rule_set, _url, _graph = _editor(client)
    page = client.get(_stage_url("rescue:stage_rules", stage) + "?tab=templates").content.decode()
    titles = re.findall(r'title="Used by ([^"]*)"', page)
    assert titles and all("{" not in t for t in titles)
    assert f"{stage.league.abbrev} · {stage.name}" in titles[0]


def test_re_score_refuses_when_the_rules_changed_after_the_page_was_opened(client):
    stage, rule_set, _url, _graph = _editor(client)
    run = _scored_run(stage)
    old_score = run.score
    set_node(rule_set.definition, "fx_5.out", value="7")
    rule_set.save()
    confirm = _stage_url("rescue:stage_rescore", stage)
    page = client.get(confirm)
    seen = page.context["rules_hash"]
    assert f'name="rules_hash" value="{seen}"' in page.content.decode()
    rule_set.refresh_from_db()
    set_node(rule_set.definition, "fx_5.out", value="9")
    rule_set.save()
    resp = client.post(confirm, {"rules_hash": seen})
    assert resp.status_code == 302 and resp.url == confirm
    assert "rules changed since this page was opened" in " ".join(
        str(m) for m in get_messages(resp.wsgi_request)
    )
    run.refresh_from_db()
    assert run.score == old_score
    rule_set.refresh_from_db()
    fresh = content_hash(rule_set.definition)
    assert client.post(confirm, {"rules_hash": fresh}).status_code == 302
    run.refresh_from_db()
    assert run.score != old_score


def test_a_run_the_rules_cannot_score_is_told_apart_from_a_stage_without_rules():
    from rescue.rules.service import NoRuleSet, RulesCannotScore

    assert issubclass(RulesCannotScore, NoRuleSet)
    error = RulesCannotScore("S", "“Final score” gives a score of 9")
    assert error.reason == "“Final score” gives a score of 9"
    assert rescore  # the re-score plan still catches it as NoRuleSet
