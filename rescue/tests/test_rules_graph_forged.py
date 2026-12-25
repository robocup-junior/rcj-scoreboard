"""Forged stored graphs and posts never 500: wrong-typed settings in stored graphs, List keys
that cannot be part of a port id."""

import copy

import pytest

from core.rule_graph import dryrun, model
from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.check import check, errors
from core.rule_graph.fields import current_values, read_settings
from core.rule_graph.summary import summaries_json
from rescue.tests.graph_builder import GraphBuilder, new_node, set_node
from rescue.tests.rules_helpers import build_editor, editor, post
from tests.helpers import change
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_editor)

WRONG = [[], {}, None, "x", 5, {"a": []}]


def _seed() -> dict:
    """The graph every forgery starts from: one node of each type and a few wires, with a List of
    a tick, a number and a choice field."""
    b = GraphBuilder("line", "Seed")
    for kind in NODE_TYPES:
        if kind != "final":
            b.graph["nodes"].append(new_node(kind, f"n_{kind}", pos={"x": 0, "y": 0}))
    fields = [
        {"key": "ok", "label": "Ok", "kind": "tick"},
        {"key": "n", "label": "N", "kind": "number"},
        {"key": "z", "label": "Z", "kind": "choice", "options": [{"key": "a", "label": "A"}]},
    ]
    model.node(b.graph, "n_list")["settings"]["fields"] = fields
    b.link("n_number.value", "n_add.terms")
    b.link("n_add.out", "n_round.in")
    b.link("n_round.out", "final.score")
    return b.graph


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


def _cases(graph: dict, one_per_type: bool) -> list:
    """Every (field path, wrong value) pair ``_sweep`` forges, without copying the graph."""
    return [(path, wrong) for path in _field_paths(graph, one_per_type) for wrong in SWEEP]


def _sweep(graph: dict, one_per_type: bool = False, part: slice = slice(None)):
    """The graph with one field replaced by each of ``SWEEP``; ``part`` picks a slice of them
    before any is copied."""
    for path, wrong in _cases(graph, one_per_type)[part]:
        yield f"{'.'.join(map(str, path))}={wrong!r}", _put(graph, path, wrong)


def _stored(rule_set, graph) -> None:
    change(rule_set, definition=graph)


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


def test_a_forged_graph_is_read_checked_and_dry_run_without_raising():
    seen = 0
    for label, forged in _forgeries(_seed()):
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
    assert seen > 30


@pytest.mark.sweep
def test_forged_stored_settings_never_500_in_the_editor(client, world):
    """A forged graph reaches the editor only as a stored row; the page renders (empty if unreadable).
    Each page render is ~0.4 s, so the default run opens only a handful of the forgeries (the editor
    sweep below posts them all)."""
    _stage, rule_set, url, _graph = editor(client, world)
    forged = list(_forgeries(_seed()))
    assert len(forged) > 50
    for label, graph in forged[:: max(1, len(forged) // 6)]:
        _stored(rule_set, graph)
        resp = client.get(url)
        assert resp.status_code == 200, label


# The exhaustive pass of test_a_forged_graph_is_read_checked_and_dry_run_without_raising (which
# forges one setting at a time): 5 s of the default run for the same rule.
@pytest.mark.sweep
def test_a_graph_with_any_field_of_the_wrong_type_is_refused_or_read_without_raising():
    seen = refused = 0
    for label, forged in _sweep(_seed()):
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


SHARDS = 32


# 500 s of the default run for one rule the single forged-editor test above and the pop-up test
# below already check on a handful of forgeries: the exhaustive pass runs in the nightly sweeps.
@pytest.mark.sweep
@pytest.mark.parametrize("shard", range(SHARDS))
def test_a_graph_with_any_field_of_the_wrong_type_never_500_in_the_editor(client, shard):
    """Each shard posts every SHARDS-th forgery, so the sweep spreads over the test workers."""
    _stage, _rule_set, url, _graph = editor(client)
    assert len(_cases(_seed(), one_per_type=True)) > 100, "all shards together forge too few graphs"
    cases = list(_sweep(_seed(), one_per_type=True, part=slice(shard, None, SHARDS)))
    assert cases, f"shard {shard} of {SHARDS} got no forgeries: the seed makes fewer than {SHARDS}"
    for label, forged in cases:
        for action in ("check", "save"):
            resp = post(client, url, forged, action)
            assert resp.status_code in (200, 302, 400), (label, action, resp.status_code)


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
def test_a_malformed_graph_is_refused_with_a_sentence(mutate):
    graph = _seed()
    mutate(graph)
    with pytest.raises(model.GraphFormatError, match=r"^[A-Z].*\.$"):
        model.read(graph)


def test_a_choice_field_whose_options_are_not_a_list_checks_without_raising():
    graph = _seed()
    lists = [n for n in graph["nodes"] if n["type"] == "list" and n["settings"].get("fields")]
    for n in lists:
        for f in n["settings"]["fields"]:
            f["kind"], f["options"] = "choice", 5
    assert lists
    check(model.read(graph))


@pytest.mark.parametrize("bad", ["km/h", "a.b"])
def test_list_and_option_keys_with_a_slash_or_dot_are_refused(client, bad):
    for fields in (
        [{"key": bad, "kind": "number"}],
        [{"key": "z", "kind": "choice", "options": [{"key": bad}, {"key": "ok"}]}],
    ):
        b = GraphBuilder("line", "Keys")
        b.add("x", "list", fields=fields)
        (problem,) = [p for p in check(b.graph) if p.code == "setting"]
        assert problem.nodes == ["x"] and problem.field == "fields" and "/" in problem.message
    node = {"id": "x", "type": "list", "settings": {}, "label": "X"}
    rows = [{"key": bad, "label": "", "kind": "number", "min": None, "max": None, "options": []}]
    _changed, errors_ = read_settings(node, {"fields": rows})
    assert "cannot contain" in errors_["fields"]
    opts = [{"key": bad, "label": "Bad"}]
    rows = [{"key": "z", "label": "", "kind": "choice", "options": opts}]
    _changed, errors_ = read_settings(node, {"fields": rows})
    assert "cannot contain" in errors_["fields"]


FORGED = [
    ("compare", {"op": []}),
    ("compare", {"op": "sideways"}),
    ("number", {"value": [1]}),
    ("number", {"value": True}),
    ("lookup", {"values": "nope"}),
    ("list", {"fields": "nope"}),
    ("count", {"max": "5"}),
    ("capped", {"max": "x"}),
    ("time", {"limit": True}),
]


def _forged(type_, setting):
    b = GraphBuilder("line", "Forged")
    node = new_node(type_, "n")
    node["settings"].update(setting)
    b.graph["nodes"].append(node)
    return b.graph


@pytest.mark.parametrize(("type_", "setting"), FORGED)
def test_a_wrong_typed_setting_is_refused_by_the_check_and_never_raises(type_, setting):
    graph = _forged(type_, setting)
    key = next(iter(setting))
    found = [p for p in check(graph) if p.code == "setting"]
    assert found and found[0].nodes == ["n"] and found[0].field == key and key in found[0].message
    # Everything that reads a stored graph tolerates it.
    summaries_json(graph)
    node = graph["nodes"][-1]
    current_values(node)
    read_settings(node, {"label": "x"})
    read_settings(node, {"label": "x", **{k: [{"value": "1"}] for k in setting}})


def test_a_forged_graph_is_refused_on_save_and_opens_in_the_pop_up(client, world):
    """One request pair per forged setting kind; the editor is built once."""
    _stage, rule_set, url, graph = editor(client, world)
    stored = copy.deepcopy(rule_set.definition)
    for type_, setting in FORGED[::2]:  # the rest check the same way; the check test has them all
        forged = copy.deepcopy(graph)
        node = new_node(type_, "forged")
        node["settings"].update(setting)
        forged["nodes"].append(node)
        resp = post(client, url, forged, "save")
        assert resp.status_code == 400 and "Not saved" in resp.content.decode(), (type_, setting)
        assert post(client, url, forged, "node_form", node="forged").status_code == 200
    assert post(client, url, forged, "check").status_code == 200
    for key in (["x"], None, ""):  # a List key that cannot be part of a port id
        b = GraphBuilder("line", "Forged key")
        b.add("x", "list", fields=[{"key": key, "kind": "number"}])
        found = [p for p in check(b.graph) if p.code == "setting"]
        assert found and "key" in found[0].message, key
        assert post(client, url, b.graph, "save").status_code == 400, key
    unwired = copy.deepcopy(graph)
    final = {"node": "final", "port": "score"}
    unwired["links"] = [link for link in unwired["links"] if link["to"] != final]
    resp = post(client, url, unwired, "save")
    assert resp.status_code == 400
    assert "needs-input" in {p["code"] for p in resp.context["problems"]}
    rule_set.refresh_from_db()
    assert rule_set.definition == stored
    set_node(graph, "bonus", value="9")
    assert post(client, url, graph, "save").status_code == 302, "a valid graph is stored"
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "bonus")["settings"]["value"] == "9"
