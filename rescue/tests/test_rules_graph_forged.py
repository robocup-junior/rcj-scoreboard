"""Forged stored graphs and posts never 500: wrong-typed settings in version 1 and 2 graphs, List keys
that cannot be part of a port id."""

import copy

import pytest

from rescue.rules.graph import dryrun, model
from rescue.rules.graph.check import check
from rescue.rules.graph.fields import read_settings
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.test_rules_graph_editor import _editor, _post
from rescue.tests.test_rules_graph_upgrade import V2, Old, as_version_1

pytestmark = pytest.mark.django_db

WRONG = [[], {}, None, "x", 5, {"a": []}]


def _forgeries(graph: dict):
    """The graph with one setting of one node, or the type of one link, replaced by each wrong value."""
    for i, n in enumerate(graph["nodes"]):
        for key, old in n.get("settings", {}).items():
            targets = [(key, None)]
            if isinstance(old, dict):
                targets += [(key, sub) for sub in old]
            for key_, sub in targets:
                for wrong in WRONG:
                    forged = copy.deepcopy(graph)
                    settings = forged["nodes"][i]["settings"]
                    if sub is None:
                        settings[key_] = wrong
                    else:
                        settings[key_][sub] = wrong
                    yield f"{n['id']}.{key_}.{sub}={wrong!r}"[:90], forged
    for i in range(len(graph["links"])):
        for wrong in WRONG:
            forged = copy.deepcopy(graph)
            forged["links"][i]["type"] = wrong
            yield f"link {i} type={wrong!r}", forged


@pytest.mark.parametrize("name", ["Rescue Line 2026", "Rescue Maze 2026"])
@pytest.mark.parametrize("as_old", [lambda g: g, as_version_1], ids=["version-2", "version-1"])
def test_a_forged_version_1_or_2_graph_is_read_checked_and_dry_run_without_raising(name, as_old):
    seen = 0
    for label, forged in _forgeries(as_old(V2[name])):
        try:
            graph = model.read(forged)
        except model.GraphFormatError:
            continue
        for run in (check, dryrun.problems):
            try:
                run(graph)
            except Exception as error:
                pytest.fail(f"{label}: {type(error).__name__}: {error}")
        seen += 1
    assert seen > 60


def test_forged_version_2_settings_never_500_in_the_editor(client):
    _stage, _rule_set, url, _graph = _editor(client)
    old = V2["Rescue Line 2026"]
    forged = [
        (label, graph)
        for label, graph in _forgeries(old)
        if label.startswith(("fl.", "pt.", "table", "l1 ", "link 0"))
        or "liveKind" in label
        or "kindField" in label
    ]
    forged += [(label, g) for label, g in _forgeries(V2["Rescue Maze 2026"]) if "field" in label]
    assert len(forged) > 30
    for label, graph in forged:
        for action in ("check", "save"):
            resp = _post(client, url, graph, action)
            assert resp.status_code in (200, 302, 400), (label, action, resp.status_code)


def test_converting_a_stored_factor_of_zero_scores_zero():
    for kind in ("factorConst", "factorCount"):
        g = Old()
        g.add("p", "fixed", points=100)
        g.add("c", "count")
        g.add("f", kind, factorMilli=0)
        g.add("m", "multiply")
        g.wire("p.points", "m.points")
        g.wire("f.factor", "m.factors")
        if kind == "factorCount":
            g.wire("c.count", "f.count")
        g.wire("m.out", "final.score")
        assert g.score({"c": 3}) == 0, kind
        assert as_version_1(g.graph)["version"] == 1
        assert evaluate_old_graph_as_v1(g, {"c": 3}) == 0


def evaluate_old_graph_as_v1(g, run):
    from rescue.rules.graph.evaluate import evaluate

    return evaluate(as_version_1(g.graph), run).score


@pytest.mark.parametrize("key", [["x"], {"a": 1}, 5, None, True, ""])
def test_a_list_field_key_that_is_not_text_is_a_problem_never_a_500(client, key):
    b = GraphBuilder("line", "Forged key")
    b.add("x", "list", fields=[{"key": key, "kind": "number"}])
    found = [p for p in check(b.graph) if p.code == "setting-type"]
    assert found and "key" in found[0].message
    _stage, _rule_set, url, _graph = _editor(client)
    for action in ("check", "save"):
        assert _post(client, url, b.graph, action).status_code in (200, 400)
    resp = _post(client, url, b.graph, "save")
    assert resp.status_code == 400


@pytest.mark.parametrize("bad", ["km/h", "a.b"])
def test_list_and_option_keys_with_a_slash_or_dot_are_refused(client, bad):
    for fields in (
        [{"key": bad, "kind": "number"}],
        [{"key": "z", "kind": "choice", "options": [{"key": bad}, {"key": "ok"}]}],
    ):
        b = GraphBuilder("line", "Keys")
        b.add("x", "list", fields=fields)
        (problem,) = [p for p in check(b.graph) if p.code == "key-chars"]
        assert problem.nodes == ["x"] and problem.field == "fields" and "/" in problem.message
    node = {"id": "x", "type": "list", "settings": {}, "label": "X"}
    rows = [{"key": bad, "label": "", "kind": "number", "min": None, "max": None, "options": []}]
    _changed, errors_ = read_settings(node, b.graph, {"fields": rows})
    assert "cannot contain" in errors_["fields"]
    opts = [{"key": bad, "label": "Bad"}]
    rows = [{"key": "z", "label": "", "kind": "choice", "options": opts}]
    _changed, errors_ = read_settings(node, b.graph, {"fields": rows})
    assert "cannot contain" in errors_["fields"]
