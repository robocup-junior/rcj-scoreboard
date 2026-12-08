"""Forged stored graphs and posts never 500: wrong-typed settings in version 1 and 2 graphs, List keys
that cannot be part of a port id."""

import copy

import pytest

from rescue.rules.graph import dryrun, model
from rescue.rules.graph.check import check, errors
from rescue.rules.graph.fields import read_settings
from rescue.rules.models import content_hash
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.test_rules_graph_editor import _editor, _post
from rescue.tests.test_rules_graph_upgrade import V2, Old, as_version_1, bundled

pytestmark = pytest.mark.django_db

WRONG = [[], {}, None, "x", 5, {"a": []}]


SWEEP = [[], {}, None, 5, "x", [1]]


def _put(graph: dict, path: tuple, value) -> dict:
    forged = copy.deepcopy(graph)
    holder = forged
    for step in path[:-1]:
        holder = holder[step]
    holder[path[-1]] = value
    return forged


def _field_paths(graph: dict, one_per_type: bool):
    """Every field of every node and link (and of a link's two ends, a List node's fields); with
    ``one_per_type`` only the first node of each type and the first link."""
    seen = set()
    for i, n in enumerate(graph["nodes"]):
        if one_per_type and n["type"] in seen:
            continue
        seen.add(n["type"])
        for key in n:
            yield ("nodes", i, key)
        for key in n.get("pos") if isinstance(n.get("pos"), dict) else ():
            yield ("nodes", i, "pos", key)
        for j, f in enumerate(n.get("settings", {}).get("fields", [])):
            for key in f:
                yield ("nodes", i, "settings", "fields", j, key)
    for i, link in enumerate(graph["links"][: 1 if one_per_type else None]):
        for key in link:
            yield ("links", i, key)
            for end in ("from", "to"):
                if key == end:
                    for part in link[end]:
                        yield ("links", i, end, part)
    for key in graph:
        yield (key,)


def _sweep(graph: dict, one_per_type: bool = False):
    """The graph with one field replaced by each of ``SWEEP``."""
    for path in _field_paths(graph, one_per_type):
        for wrong in SWEEP:
            yield f"{'.'.join(map(str, path))}={wrong!r}", _put(graph, path, wrong)


def _stored(rule_set, graph) -> bool:
    """Store ``graph`` as the row's rules; False when the row cannot be saved (its shape is refused
    by the reader, which the reader tests cover)."""
    try:
        content_hash(graph)  # the row's hash needs a graph the reader accepts
    except model.GraphFormatError:
        return False
    rule_set.definition = graph
    rule_set.save()
    return True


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


def test_forged_stored_version_2_settings_never_500_in_the_editor(client):
    """A version 2 graph reaches the converter only as a stored row; the editor page renders it."""
    _stage, rule_set, url, _graph = _editor(client)
    old = V2["Rescue Line 2026"]
    forged = [
        (label, graph)
        for label, graph in _forgeries(old)
        if label.startswith(("t_", "fl_", "in_stretches", "in_last", "link 0"))
        or "liveKind" in label
        or "kindField" in label
    ]
    assert len(forged) > 100
    forged += [(label, g) for label, g in _forgeries(V2["Rescue Maze 2026"]) if "field" in label]
    assert len(forged) > 30
    for label, graph in forged[:: max(1, len(forged) // 60)]:
        if not _stored(rule_set, graph):
            continue
        resp = client.get(url)
        assert resp.status_code == 200, label


GRAPHS = {
    "line-v2": lambda: V2["Rescue Line 2026"],
    "maze-v2": lambda: V2["Rescue Maze 2026"],
    "line-v3": lambda: bundled("Rescue Line 2026"),
}


@pytest.mark.parametrize("which", GRAPHS)
def test_a_graph_with_any_field_of_the_wrong_type_is_refused_or_read_without_raising(which):
    seen = refused = 0
    for label, forged in _sweep(GRAPHS[which]()):
        try:
            graph = model.read(forged)
        except model.GraphFormatError as error:
            assert str(error).endswith("."), label
            refused += 1
            continue
        try:
            if not errors(check(graph)):  # the editor dry-runs only a graph the check accepts
                dryrun.problems(graph)
        except Exception as error:
            pytest.fail(f"{label}: {type(error).__name__}: {error}")
        seen += 1
    assert seen > 100 and refused > 100


@pytest.mark.parametrize("which", GRAPHS)
def test_a_graph_with_any_field_of_the_wrong_type_never_500_in_the_editor(client, which):
    _stage, rule_set, url, _graph = _editor(client)
    sent = 0
    for label, forged in _sweep(GRAPHS[which](), one_per_type=True):
        if which.endswith("-v2"):  # an old version is only ever a stored row: render the page
            if _stored(rule_set, forged):
                assert client.get(url).status_code == 200, label
            sent += 2
            continue
        for action in ("check", "save"):
            resp = _post(client, url, forged, action)
            assert resp.status_code in (200, 302, 400), (label, action, resp.status_code)
            sent += 1
    assert sent > 200


@pytest.mark.parametrize(
    "mutate",
    [
        lambda g: g["nodes"][0].update(type=[]),
        lambda g: g["nodes"][0].update(type={}),
        lambda g: g["links"][0]["from"].update(port=[]),
        lambda g: g["links"][0]["to"].update(port={}),
        lambda g: g["nodes"][0].update(label=5),
        lambda g: g.update(nodes={}),
    ],
    ids=["type-list", "type-dict", "from-port-list", "to-port-dict", "label-number", "nodes-dict"],
)
def test_a_malformed_old_graph_is_refused_with_a_sentence(mutate):
    graph = copy.deepcopy(V2["Rescue Line 2026"])
    mutate(graph)
    with pytest.raises(model.GraphFormatError, match=r"^[A-Z].*\.$"):
        model.read(graph)


def test_a_choice_field_whose_options_are_not_a_list_converts_without_raising():
    graph = copy.deepcopy(V2["Rescue Line 2026"])
    lists = [n for n in graph["nodes"] if n["type"] == "list" and n["settings"].get("fields")]
    for n in lists:
        for f in n["settings"]["fields"]:
            f["kind"], f["options"] = "choice", 5
    assert lists
    check(model.read(graph))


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
