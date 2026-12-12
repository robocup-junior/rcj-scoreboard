"""The league's parts against its Overall graph: new parts are added unwired, unwired and removed
parts are flagged."""

from types import SimpleNamespace

from documents.graphs import bundled, overall


def part(key, kind="run", label=None):
    return SimpleNamespace(key=key, kind=kind, label=label or key)


PARTS = [part("stage:1", "run", "Main"), part("document:1", "document", "Poster")]


def codes(graph, parts):
    return [(p.code, p.nodes) for p in overall.part_problems(graph, parts)]


def test_a_graph_built_from_the_parts_has_nothing_to_flag():
    graph = bundled.overall_graph("rescue", PARTS)
    assert codes(graph, PARTS) == []


def test_a_new_stage_is_added_unwired_and_flagged_not_counted():
    graph = bundled.overall_graph("rescue", PARTS)
    parts = [*PARTS, part("stage:2", "run", "Final")]
    assert codes(graph, parts) == [("part-not-counted", [])]  # no node yet

    synced = overall.sync_parts(graph, parts)
    assert [n["id"] for n in synced["nodes"]][-1] == "part_stage_2"
    assert codes(synced, parts) == [("part-not-counted", ["part_stage_2"])]
    assert overall.sync_parts(synced, parts) == synced
    assert len(graph["nodes"]) == len(synced["nodes"]) - 1  # the input is not changed


def test_a_part_of_a_removed_stage_is_flagged_and_counts_nothing():
    graph = bundled.overall_graph("rescue", PARTS)
    assert codes(graph, PARTS[1:]) == [("part-removed", ["part_stage_1"])]


def test_a_part_with_weight_zero_still_leads_to_the_final_score():
    graph = bundled.overall_graph("rescue", PARTS, {"stage:1": 0, "documents": 100})
    assert codes(graph, PARTS) == []
    assert overall.counted_keys(graph, PARTS, nonzero=True) == {"document:1"}


def test_a_part_weight_is_read_through_the_normalize_chain_to_its_weights_entry():
    graph = bundled.overall_graph("rescue", PARTS, {"stage:1": 60, "documents": 40})
    weights = overall.part_weights(graph, PARTS)
    assert weights["stage:1"] == overall.PartWeight("60%", "")
    assert weights["document:1"] == overall.PartWeight("40%", "to the maximum")
    assert overall.part_weights(graph, [part("stage:9")])["stage:9"] == overall.PartWeight()


def test_documents_that_share_one_weight_say_so():
    parts = [*PARTS, part("document:2", "document", "Video")]
    graph = bundled.overall_graph("rescue", parts, {"stage:1": 80, "documents": 20})
    weights = overall.part_weights(graph, parts)
    assert weights["document:1"] == overall.PartWeight("20% shared by 2 parts", "to the maximum")
    assert weights["document:2"] == weights["document:1"]


def test_a_weight_typed_with_a_comma_does_not_break_the_counted_parts():
    graph = bundled.overall_graph("rescue", PARTS, {"stage:1": 80, "documents": 20})
    weights = next(n for n in graph["nodes"] if n["type"] == "weighted")
    weights["settings"]["entries"][0]["weight"] = "80,5"
    for node in graph["nodes"]:
        node.pop("settings") if node["type"] == "number" else None  # a node without settings

    assert overall.counted_keys(graph, PARTS, nonzero=True) == {"stage:1", "document:1"}
