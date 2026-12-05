from rescue.rules.graph import dryrun
from rescue.tests.graph_builder import GraphBuilder


def _scoring_graph():
    b = GraphBuilder("line", "t")
    b.add("tick", "tick")
    b.add("n", "count", max=5)
    b.add("p", "pointsPer", points=2)
    b.add("s", "sum")
    b.link("n.count", "p.count")
    b.link("p.points", "s.terms")
    b.link("s.out", "final.score")
    return b.graph


def _table_graph(table):
    b = GraphBuilder("line", "t")
    b.add(
        "l",
        "list",
        fields=[{"key": "q", "label": "Q", "kind": "count", "by": "judge"}],
    )
    b.add("t", "table", lookup="quantity", field="q", table=table)
    b.add("r", "rounding")
    b.link("l.rows", "t.rows")
    b.link("t.points", "r.in")
    b.link("r.out", "final.score")
    return b.graph


def test_a_graph_that_scores_has_no_dry_run_problem():
    assert dryrun.problems(_scoring_graph()) == []


def test_the_dry_run_names_the_node_the_engine_fails_on():
    # A quantity table must be keyed by numbers; a list of points cannot be read as one.
    (problem,) = dryrun.problems(_table_graph([1, 2, 3]))
    assert (problem.level, problem.code, problem.nodes) == ("error", "dry-run", ["t"])
    assert problem.message


def test_sample_runs_cover_every_choice_of_a_list_field():
    b = GraphBuilder("line", "t")
    options = [{"key": k, "label": k} for k in ("live", "dead")]
    zones = [{"key": k, "label": k} for k in ("green", "red")]
    b.add(
        "v",
        "list",
        fields=[
            {"key": "kind", "label": "Kind", "kind": "choice", "by": "judge", "options": options},
            {"key": "zone", "label": "Zone", "kind": "choice", "by": "judge", "options": zones},
            {"key": "n", "label": "N", "kind": "number", "by": "judge"},
        ],
    )
    b.add("n", "count")
    b.add("t", "time")
    b.add("m", "tickMap")
    runs = dryrun.sample_runs(b.graph)
    assert {} in runs
    full = next(r for r in runs if r.get("n"))
    combos = {(row["kind"], row["zone"]) for row in full["v"]}
    assert combos == {(k, z) for k in ("live", "dead") for z in ("green", "red")}
    assert {row["n"] for r in runs for row in r.get("v", [])} == {0, 2}
    assert full["t"] == 1
    assert full["m"] == [{"done": True, "n": 1}, {"done": True, "n": 2}]


def test_sample_runs_stop_at_twelve_rows_per_list():
    b = GraphBuilder("line", "t")
    letters = [{"key": str(i), "label": str(i)} for i in range(5)]
    fields = [
        {"key": k, "label": k, "kind": "choice", "by": "judge", "options": letters}
        for k in ("a", "b")
    ]
    b.add("v", "list", fields=fields)
    assert all(len(r.get("v", [])) <= 12 for r in dryrun.sample_runs(b.graph))


def test_a_count_is_filled_at_its_max_or_three():
    b = GraphBuilder("line", "t")
    b.add("a", "count", max=7)
    b.add("b", "count")
    b.add("c", "capped", max=2)
    full = next(r for r in dryrun.sample_runs(b.graph) if r)
    assert (full["a"], full["b"], full["c"]) == (7, 3, 2)


def test_the_dry_run_passes_the_unfilled_run():
    b = GraphBuilder("simulation", "t")
    b.add("t", "time")
    b.add("c", "count")
    b.link("c.count", "final.score")
    b.link("t.time", "final.time")
    assert {} in dryrun.sample_runs(b.graph)
    assert dryrun.problems(b.graph) == []


def test_a_garbled_graph_gives_a_problem_not_an_exception():
    for junk in (None, "x", [], {"format": "nope"}, {"nodes": 3}):
        assert all(run == {} for run in dryrun.sample_runs(junk))
        (problem,) = dryrun.problems(junk)
        assert problem.code == "dry-run"
    loop = _scoring_graph()
    loop["nodes"].append({"id": 5, "type": "list", "settings": {"fields": "x"}})
    loop["nodes"].append({"type": ["list"]})
    assert all(p.code == "dry-run" for p in dryrun.problems(loop))
