"""Review 5: a List field keeps its Lowest and Highest, a whole number above ``INT_MAX`` is refused
(and never breaks the editor), the node pop-up does bounded work, the library editor's Save is atomic."""

import copy
import json
from unittest import mock

import pytest
from django.urls import reverse

from rescue.rules import editor_forms, library
from rescue.rules.graph import model
from rescue.rules.graph.check import check
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.graph.fields import current_values, read_settings
from rescue.rules.graph.summary import summaries_json
from rescue.rules.graph.units import INT_MAX
from rescue.rules.models import RescueRuleSet, content_hash
from rescue.rules.views import LibraryEditView
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.test_rules_graph_editor import _editor, _post

pytestmark = pytest.mark.django_db

HUGE = 10**400


def _one_list(*fields):
    """A List ``l`` whose first field's column is the final score (summed)."""
    b = GraphBuilder("line", "Fields")
    b.add("l", "list", fields=list(fields))
    b.add("s", "sum")
    b.link("l.f", "s.in")
    b.link("s.out", "final.score")
    return b


def _score(b, *rows):
    return evaluate(b.graph, {"l": list(rows)}).score


# --- a field is held to its Lowest and Highest -------------------------------------------------


def test_a_count_field_is_held_between_its_lowest_and_highest():
    b = _one_list({"key": "f", "kind": "count", "min": 2, "max": 5})
    # one row per value: 0 -> 2 (lowest), 3 stays, 9 -> 5 (highest), -4 -> 2 : 2 + 3 + 5 + 2
    assert _score(b, {"f": 0}, {"f": 3}, {"f": 9}, {"f": -4}) == 12


def test_a_count_field_with_an_empty_bound_is_open_on_that_side():
    b = _one_list({"key": "f", "kind": "count", "max": 5})
    assert _score(b, {"f": -7}, {"f": 9}) == -7 + 5
    b = _one_list({"key": "f", "kind": "count", "min": 1})
    assert _score(b, {"f": 0}, {"f": 9}) == 1 + 9


def test_a_number_field_with_a_lowest_is_raised_to_it():
    b = _one_list({"key": "f", "kind": "number", "min": 1})
    assert _score(b, {"f": 0}, {"f": 4}) == 1 + 4


def test_a_capped_field_keeps_its_floor_of_0_and_its_highest():
    b = _one_list({"key": "f", "kind": "capped", "min": -3, "max": 4})
    assert _score(b, {"f": -2}, {"f": 2}, {"f": 9}) == 0 + 2 + 4


@pytest.mark.parametrize("bound", [{"field": "allowed"}, 2.5, "3", [3], True])
def test_a_stored_bound_that_is_not_a_whole_number_is_open_when_scoring(bound):
    b = _one_list(
        {"key": "f", "kind": "capped", "max": bound, "min": bound},
        {"key": "allowed", "kind": "count"},
    )
    assert _score(b, {"f": 5, "allowed": 2}, {"f": 4}) == 5 + 4


@pytest.mark.parametrize("bound", [{"field": "allowed"}, 2.5, "3", [3], True])
@pytest.mark.parametrize("which", ["min", "max"])
def test_the_check_refuses_a_field_bound_that_is_not_a_whole_number(bound, which):
    graph = _one_list({"key": "f", "kind": "count", which: bound}).graph
    found = [p for p in check(graph) if p.code == "setting-type" and p.nodes == ["l"]]
    assert len(found) == 1 and found[0].field == "fields"
    assert "“List”" in found[0].message or "field “f”" in found[0].message
    assert "must be a whole number" in found[0].message


def test_a_bound_above_int_max_is_held_to_it_when_scoring():
    b = _one_list({"key": "f", "kind": "count", "min": -HUGE, "max": HUGE})
    assert _score(b, {"f": 7}) == 7


# --- a whole number above INT_MAX -----------------------------------------------------------------


def _forged(kind, key, value):
    b = GraphBuilder("line", "Forged")
    b.add("n", kind, **{key: value})
    return b.graph


CASES = [("count", "max"), ("count", "min"), ("capped", "max"), ("time", "limit")]


@pytest.mark.parametrize(("kind", "key"), CASES)
def test_the_check_names_the_node_and_the_setting_of_a_number_above_int_max(kind, key):
    graph = _forged(kind, key, HUGE)
    problems = [p for p in check(graph) if p.code == "setting-type" and p.nodes == ["n"]]
    assert len(problems) == 1 and problems[0].field == key
    assert f"must be between -{INT_MAX} and {INT_MAX}" in problems[0].message
    assert "“" in problems[0].message  # names the node and the setting


def test_the_check_refuses_a_list_field_bound_above_int_max():
    graph = _one_list({"key": "f", "kind": "count", "max": HUGE}).graph
    messages = [p.message for p in check(graph) if p.code == "setting-type"]
    assert any("field “f”" in m and "Highest" in m for m in messages)


def test_int_max_itself_is_fine():
    assert not [p for p in check(_forged("count", "max", INT_MAX)) if p.code == "setting-type"]


@pytest.mark.parametrize(("kind", "key"), [("count", "max"), ("capped", "max"), ("time", "limit")])
def test_a_400_digit_number_is_refused_cleanly_by_check_save_and_apply(client, kind, key):
    _stage, rule_set, url, graph = _editor(client)
    before = rule_set.definition
    graph["nodes"].append(
        {"id": "big", "type": kind, "label": "Big", "settings": {key: HUGE}, "binds": ""}
    )
    checked = _post(client, url, graph, "check")
    assert checked.status_code == 200
    assert any(
        p["field"] == key and "must be between" in p["message"] for p in checked.json()["problems"]
    )
    saved = _post(client, url, graph, "save")
    assert saved.status_code == 400 and "must be between" in saved.content.decode()
    rule_set.refresh_from_db()
    assert rule_set.definition == before
    for typed in (str(HUGE), HUGE, "9" * 5000):
        applied = _post(
            client, url, graph, "apply", node="big", values=json.dumps({key: typed})
        ).json()
        assert applied["ok"] is False and list(applied["errors"]) == [key]
        assert str(INT_MAX) in applied["errors"][key]
    # the pop-up of the node that holds it still opens
    assert _post(client, url, graph, "node_form", node="big").status_code == 200


def test_a_list_field_row_refuses_a_bound_above_int_max_at_the_rows():
    b = _one_list({"key": "f", "kind": "count"})
    row = {"key": "f", "label": "F", "kind": "count", "min": None, "max": str(HUGE), "options": []}
    _item, errors = read_settings(model.node(b.graph, "l"), b.graph, {"fields": [row]})
    assert "Row 1" in errors["fields"] and str(INT_MAX) in errors["fields"]


@pytest.mark.parametrize(("kind", "key"), CASES)
def test_a_stored_graph_holding_such_a_number_still_opens_checks_and_scores(client, kind, key):
    _stage, rule_set, url, graph = _editor(client)
    graph["nodes"].append(
        {"id": "big", "type": kind, "label": "Big", "settings": {key: HUGE}, "binds": ""}
    )
    rule_set.definition = graph  # written around the model
    rule_set.save()
    assert client.get(url).status_code == 200
    stored = rule_set.definition
    assert _post(client, url, stored, "check").status_code == 200
    assert _post(client, url, stored, "save").status_code == 400
    assert _post(client, url, stored, "node_form", node="big").status_code == 200
    node = model.node(model.read(stored), "big")
    assert summaries_json(stored) is not None
    assert current_values(node, stored)[key] == HUGE
    result = evaluate(stored, {"big": 7})  # clamps the bound: no overflow, no crash
    assert result.score is not None


def test_a_forged_bound_clamps_when_scoring():
    b = GraphBuilder("line", "Clamp")
    b.add("c", "count", max=HUGE, min=-HUGE)
    b.add("t", "time", limit=HUGE)
    b.link("c.count", "final.score")
    b.link("t.time", "final.time")
    result = evaluate(b.graph, {"c": 7, "t": 12})
    assert (result.score, result.time_seconds) == (7, 12)
    set_node(b.graph, "c", max=-HUGE, min=None)
    assert evaluate(b.graph, {"c": 7}).score == -INT_MAX


# --- the node pop-up does bounded work on a huge List -------------------------------------------------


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


@pytest.mark.parametrize(("fields", "options"), [(40, 1000), (20, 1000)])
def test_the_node_popup_builds_each_nodes_ports_once_and_lists_a_bounded_number_of_targets(
    fields, options
):
    graph = _huge_list(fields, options)
    found = check(graph)
    count = len(graph["nodes"])
    for node_id in ("l", "and1"):
        with (
            mock.patch.object(editor_forms, "ports_of", wraps=editor_forms.ports_of) as forms_ports,
            mock.patch("rescue.rules.graph.catalogue.ports_of") as other_ports,
            mock.patch("rescue.rules.graph.catalogue.can_connect") as connect,
        ):
            other_ports.side_effect = AssertionError("rebuilt a node's ports")
            popup = editor_forms.node_popup(model.node(graph, node_id), graph, found)
        assert forms_ports.call_count <= count, node_id  # once per node, however many ports it has
        assert connect.call_count == 0
        assert len(popup["targets"]) <= editor_forms.MAX_BLOCKS
        assert all(len(b["choices"]) <= editor_forms.MAX_CHOICES for b in popup["targets"])
        assert len(popup["connections"]) <= editor_forms.MAX_PORT_ROWS + 1
    # the List's outputs: only some get a pick list, the rest are counted
    list_popup = editor_forms.node_popup(model.node(graph, "l"), graph, found)
    assert len(list_popup["targets"]) == editor_forms.MAX_BLOCKS
    assert list_popup["more_target_ports"] == fields * options - editor_forms.MAX_BLOCKS
    assert list_popup["hidden_ports"] == fields * options - editor_forms.MAX_PORT_ROWS
    # an And node's input lists the List's outputs: the first 1000 and a count of the rest
    popup = editor_forms.node_popup(model.node(graph, "and1"), graph, found)
    (block,) = [
        b for b in popup["targets"] if b["direction"] == "from" and b["port"].id == "inputs"
    ]
    assert len(block["choices"]) == editor_forms.MAX_CHOICES
    assert block["more"] == fields * options + 2 - editor_forms.MAX_CHOICES  # +2: the other Ands


def test_a_huge_lists_popup_request_answers_and_says_what_it_leaves_out(client):
    _stage, _rule_set, url, _graph = _editor(client)
    graph = _huge_list(20, 1000)
    for action, node in (("node_form", "l"), ("node_form", "and1")):
        resp = _post(client, url, graph, action, node=node)
        assert resp.status_code == 200
        assert b"drag from the port on the canvas" in resp.content


# --- a number that is not finite -------------------------------------------------------------------------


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


@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("where", ["pos", "settings", "min", "max"])
@pytest.mark.parametrize("action", ["check", "save", "try"])
def test_1e400_anywhere_is_refused_as_unreadable_and_stores_nothing(client, where, sign, action):
    _stage, rule_set, url, graph = _editor(client)
    before = rule_set.definition
    graph["nodes"].append(
        {"id": "x", "type": "count", "label": "X", "settings": {}, "binds": "", "pos": {}}
    )
    resp = _post(client, url, _with_infinity(graph, where, sign), action)
    assert resp.status_code == 400
    assert "could not be read" in resp.content.decode()
    rule_set.refresh_from_db()
    assert rule_set.definition == before


def test_a_graph_holding_infinity_that_got_past_the_parser_names_the_node_or_is_a_format_problem():
    b = GraphBuilder("line", "Inf")
    b.add("c", "count", unknown=float("inf"))
    b.add("d", "count", pos={"x": float("-inf"), "y": 0})
    named = [p for p in check(b.graph) if "not finite" in p.message]
    assert sorted(p.nodes[0] for p in named) == ["c", "d"]
    b.link("c.count", "final.score", weight=float("nan"))
    assert [p.code for p in check(b.graph)] == ["format"]


# --- the library editor's Save is atomic ----------------------------------------------------------------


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
        _post(client, url, first, "save", base_hash=opened_with).status_code == 302
    )  # the first lands
    refused = _post(client, url, second, "save", base_hash=opened_with)  # opened before it
    assert refused.status_code == 400 and "Someone else changed" in refused.content.decode()
    row.refresh_from_db()
    assert row.definition["name"] == "First"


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
        resp = _post(client, url, mine, "save", base_hash=opened_with)
    assert lock.called
    assert resp.status_code == 400 and "Someone else changed" in resp.content.decode()
    row.refresh_from_db()
    assert row.definition["name"] == "Theirs"
