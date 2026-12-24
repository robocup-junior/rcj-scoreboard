"""Shrink the default test run (docs/TESTING.md): measure it, rank the tests to move, mark them.

uv run python scripts/test_cost.py measure [-- PYTEST ARGS]   per-test time and line coverage
uv run python scripts/test_cost.py rank > picks.tsv           tests to move to the sweep tier
uv run python scripts/test_cost.py mark picks.tsv             add @pytest.mark.sweep to each
uv run python scripts/test_cost.py merge FILE                 one world for a file's plain tests

A pick is a test function with all its parametrized cases. Read picks.tsv and delete the lines
whose test should stay before `mark`: a test can lose no line and still be the only check of a rule.
A module-scoped fixture's time and lines count for the first test that asks for it.
"""

import argparse
import ast
import heapq
import os
import re
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from array import array
from collections import Counter, defaultdict
from pathlib import Path

APPS = ["core", "soccer", "rescue", "documents", "inspection", "interviews", "regional"]
OUT = Path("test-results/cost")


def measure(args):
    OUT.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "pytest", "-n", args.workers, "--dist", "loadgroup"]
    cmd += [f"--cov={app}" for app in APPS]
    cmd += ["--cov-context=test", "--cov-report=", f"--junitxml={OUT / 'junit.xml'}"]
    # ctrace: coverage's default on Python 3.14 (sysmon) credits a line only to the first test
    # that runs it.
    env = {**os.environ, "COVERAGE_FILE": str(OUT / "coverage"), "COVERAGE_CORE": "ctrace"}
    return subprocess.run(cmd + args.pytest_args, env=env).returncode


def _plain(node_id):
    """Without the `@group` that `--dist loadgroup` appends to an xdist_group test."""
    return re.sub(r"@[^@\]:]*$", "", node_id)


def _junit_id(classname, name):
    parts = classname.split(".")
    end = next((i for i, p in enumerate(parts) if p.startswith("test_")), len(parts) - 1)
    return _plain("::".join(["/".join(parts[: end + 1]) + ".py", *parts[end + 1 :], name]))


def load(out):
    """-> (lines, cost, imported): per test a {file: bitmask of lines} and its seconds; `imported`
    holds the lines that ran outside any test (at import), which no move can lose."""
    db = sqlite3.connect(out / "coverage")
    files = dict(db.execute("select id, path from file"))
    contexts = dict(db.execute("select id, context from context"))
    lines, imported = defaultdict(dict), {}
    for file_id, context_id, numbits in db.execute("select * from line_bits"):
        test = _plain(contexts[context_id].rsplit("|", 1)[0])
        target = lines[test] if test else imported
        path = files[file_id]
        target[path] = target.get(path, 0) | int.from_bytes(numbits, "little")
    db.close()
    cost = defaultdict(float)
    for case in ET.parse(out / "junit.xml").iter("testcase"):
        skipped = case.find("skipped")
        if skipped is not None and skipped.get("type") != "pytest.xfail":
            continue  # it did not run, so it has no time to save
        cost[_junit_id(case.get("classname"), case.get("name"))] += float(case.get("time"))
    return lines, cost, imported


def _bits(path, mask):
    return ((path, i) for i, bit in enumerate(reversed(bin(mask)[2:])) if bit == "1")


def rank(lines, cost, imported, max_lost, seconds=None, keep=()):
    """Picks in the order to move them: fewest lines lost per second saved first.

    -> [(unit, cases, seconds, lines newly lost, lines lost so far)]. Stops after `seconds` are
    saved; a unit that would take the loss past `max_lost` lines stays.
    """
    tests = defaultdict(list)
    for test in set(cost) | set(lines):
        tests[test.split("[")[0]].append(test)
    ids, covered = {}, {}
    for unit, cases in tests.items():
        union = {}
        for case in cases:
            for path, mask in lines.get(case, {}).items():
                union[path] = union.get(path, 0) | mask
        covered[unit] = array(
            "I",
            (
                ids.setdefault(line, len(ids))
                for path, mask in union.items()
                for line in _bits(path, mask & ~imported.get(path, 0))
            ),
        )
    holders = Counter(line for unit in covered for line in covered[unit])
    spent = {unit: sum(cost.get(t, 0) for t in cases) for unit, cases in tests.items()}

    def loss(unit):
        return sum(holders[line] == 1 for line in covered[unit])

    def score(unit):
        return (loss(unit) / max(spent[unit], 0.01), -spent[unit], unit)

    # tests/ checks the test helpers themselves.
    heap = [
        score(u)
        for u, cases in tests.items()
        if not u.startswith(("tests/", *keep)) and any(t in cost for t in cases)
    ]
    heapq.heapify(heap)
    picks, lost, saved = [], 0, 0.0
    while heap and (seconds is None or saved < seconds):
        unit = heapq.heappop(heap)[2]
        # A unit's loss only grows as others move, so a stale score is re-queued, never too high.
        now = score(unit)
        if heap and now > heap[0]:
            heapq.heappush(heap, now)
            continue
        new = loss(unit)
        if lost + new > max_lost:
            continue
        lost += new
        saved += spent[unit]
        for line in covered[unit]:
            holders[line] -= 1
        picks.append((unit, len(tests[unit]), spent[unit], new, lost))
    return picks


def rank_command(args):
    import coverage

    lines, cost, imported = load(args.out)
    cov = coverage.Coverage(data_file=str(args.out / "coverage"))
    cov.load()
    statements = sum(len(cov.analysis2(f)[1]) for f in cov.get_data().measured_files())
    picks = rank(
        lines, cost, imported, int(statements * args.max_loss / 100), args.seconds, args.keep
    )
    print(f"# {statements} statements, {sum(cost.values()):.0f} test seconds measured")
    print("# test\tcases\tseconds\tlines lost\tcoverage points lost so far")
    for unit, cases, sec, new, lost in picks:
        print(f"{unit}\t{cases}\t{sec:.2f}\t{new}\t{100 * lost / statements:.2f}")


def mark(picks_file, root=Path(".")):
    """Add `@pytest.mark.sweep` to each test named in the first column of `picks_file`."""
    wanted = defaultdict(list)
    for row in Path(picks_file).read_text(encoding="utf-8-sig").splitlines():
        if row.strip() and not row.startswith("#"):
            path, _, name = row.split("\t")[0].partition("::")
            wanted[path].append(name.split("::"))
    for path, names in wanted.items():
        file = root / path
        source = file.read_text(encoding="utf-8")
        tree = ast.parse(source)
        rows = source.split("\n")
        inserts = []
        for parts in names:
            node = tree
            for part in parts:
                node = next(n for n in node.body if getattr(n, "name", None) == part)
            if any(ast.unparse(d) == "pytest.mark.sweep" for d in node.decorator_list):
                continue
            first = min([d.lineno for d in node.decorator_list] + [node.lineno])
            inserts.append((first - 1, " " * node.col_offset + "@pytest.mark.sweep"))
        if not inserts:
            continue
        for index, text in sorted(inserts, reverse=True):
            rows.insert(index, text)
        imports = [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
        if not any(
            isinstance(n, ast.Import) and "pytest" in [a.name for a in n.names] for n in imports
        ):
            at = next((n for n in imports if getattr(n, "module", "") != "__future__"), None)
            # A file with no other import: below its docstring and `from __future__` lines.
            head = [n for n in tree.body if n in imports or isinstance(n, ast.Expr)]
            after = head[-1].end_lineno if head and head[0] is tree.body[0] else 0
            rows.insert(at.lineno - 1 if at else after, "import pytest")
        file.write_text("\n".join(rows), encoding="utf-8", newline="\n")
    print(f"marked tests in {len(wanted)} files; now run ruff check --fix and ruff format")


# Fixtures the module builds once (conftest.py), so a merged test can ask for them up front.
STABLE = {"tournament", "league", "stage", "host", "scorer", "region_admin"}
# A test asking for one of these needs a test of its own.
# monkeypatch: an autouse fixture (conftest.py) starts it first, so a facet never undoes it.
ALONE = {"request", "monkeypatch", "transactional_db", "live_server", "django_db_reset_sequences"}


def _is_fixture(node):
    return any(ast.unparse(d).startswith("pytest.fixture") for d in node.decorator_list)


def _has_marks(node, defined, seen=()):
    """Whether parametrize values carry `marks=`, also through this file's lists and functions."""
    # shortcut: imported values are not followed; `cases` then fails on a marked one.
    return any(
        (isinstance(n, ast.keyword) and n.arg == "marks")
        or (
            isinstance(n, ast.Name)
            and n.id not in seen
            and any(_has_marks(d, defined, (*seen, n.id)) for d in defined.get(n.id, ()))
        )
        for n in ast.walk(node)
    )


def _needs_alone(path, tree):
    """ALONE plus the fixtures of `tree` and of the conftest.py files above that depend on one."""
    # shortcut: fixtures imported from other modules are not followed; read the merged file.
    trees = [tree] + [
        ast.parse(conftest.read_text(encoding="utf-8"))
        for parent in path.resolve().parents
        if (conftest := parent / "conftest.py").is_file()
    ]
    asks = [
        (n.name, {a.arg for a in n.args.args})
        for t in trees
        for n in ast.walk(t)
        if isinstance(n, ast.FunctionDef)
        and _is_fixture(n)
        and "autouse" not in ast.unparse(n.decorator_list[0])
    ]
    alone = set(ALONE)
    while found := {name for name, args in asks if args & alone} - alone:
        alone |= found
    return alone


def _db_arguments(nodes):
    """Whether these marks hold a `django_db` with arguments (transaction=True...)."""
    return any(
        isinstance(n, ast.Call)
        and ast.unparse(n.func) == "pytest.mark.django_db"
        and (n.args or n.keywords)
        for node in nodes
        for n in ast.walk(node)
    )


def _pytestmarks(body):
    return [
        n.value
        for n in body
        if isinstance(n, ast.Assign) and any(ast.unparse(t) == "pytestmark" for t in n.targets)
    ]


def _may_skip(node, defined, seen=()):
    """Whether it calls `pytest.skip` or `run_node`, also through this file's functions."""
    # shortcut: imported helpers that skip are not followed; read the merged file.
    for n in ast.walk(node):
        if isinstance(n, ast.Name | ast.Attribute):
            text = ast.unparse(n)
            if text == "pytest.skip" or text.split(".")[-1] == "run_node":
                return True
            if (
                isinstance(n, ast.Name)
                and n.id not in seen
                and any(
                    _may_skip(d, defined, (*seen, n.id))
                    for d in defined.get(n.id, ())
                    if isinstance(d, ast.FunctionDef)
                )
            ):
                return True
    return False


def merge(file):
    """Turn a file's plain tests (per module and class) into facets of one test (tests/facets.py).

    A starting point: read the result, then run the file.
    """
    path = Path(file)
    source = path.read_text(encoding="utf-8")
    rows = source.split("\n")
    tree = ast.parse(source)
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    fixtures = {n.name for n in tree.body if isinstance(n, ast.FunctionDef) and _is_fixture(n)}
    parametrized = {
        n.name
        for n in functions
        if _is_fixture(n) and any("params" in ast.unparse(d) for d in n.decorator_list)
    }
    defined = defaultdict(list)  # every definition of a name: too many only leaves a test unmerged
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef):
            defined[n.name].append(n)
        elif isinstance(n, ast.Assign | ast.AnnAssign | ast.AugAssign) and n.value:
            for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                if isinstance(t, ast.Name):
                    defined[t.id].append(n.value)
    edits, merged, need_cases = [], 0, False
    containers = [(None, tree.body)]
    containers += [(n, n.body) for n in tree.body if isinstance(n, ast.ClassDef)]
    alone = _needs_alone(path, tree)
    if _db_arguments(_pytestmarks(tree.body)):
        containers = []  # the merged test's bare django_db would override the module's arguments
    for cls, body in containers:
        if cls and _db_arguments(cls.decorator_list + _pytestmarks(cls.body)):
            continue
        taken = {getattr(n, "name", None) for n in body}
        local = fixtures | ({n.name for n in body if n in functions and _is_fixture(n)})
        members = []
        for node in body:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
                continue
            # A second def of an existing name would silently replace it.
            if node.name.replace("test_", "facet_", 1) in taken or _may_skip(node, defined):
                continue
            args = [a.arg for a in node.args.args if a.arg != "self"]
            params = []
            for deco in node.decorator_list:
                text = ast.unparse(deco)
                if text.startswith("pytest.mark.parametrize(") and len(deco.args) >= 2:
                    # `cases` keeps only the values, so a marked case stays its own test.
                    indirect = any(k.arg == "indirect" for k in deco.keywords)
                    if indirect or _has_marks(deco.args[1], defined):
                        break
                    params.append(deco)
                elif text != "pytest.mark.django_db":
                    break
            else:
                if set(args) & (alone | parametrized):
                    continue
                names = set()
                for deco in params:
                    value = ast.literal_eval(deco.args[0])
                    value = value.split(",") if isinstance(value, str) else value
                    names |= {v.strip() for v in value}
                members.append((node, [a for a in args if a not in names], params))
        if len(members) < 2:
            continue
        static = STABLE - local
        for _, args, _ in members:
            static &= set(args)
        static = sorted(static)
        merged += len(members)
        indent = " " * members[0][0].col_offset
        signature = (["self"] if cls else []) + ["request", *static]
        scenarios = "test_scenarios"
        while scenarios in taken:
            scenarios += "_merged"
        out = [
            "",
            f"{indent}@pytest.mark.django_db",
            f"{indent}def {scenarios}({', '.join(signature)}):",
            f'{indent}    """Facets of one world: each block runs in a rolled-back savepoint."""',
        ]
        for node, args, params in members:
            for deco in node.decorator_list:
                edits.append((deco.lineno - 1, deco.end_lineno, []))
            line = rows[node.lineno - 1]
            edits.append(
                (node.lineno - 1, node.lineno, [line.replace("def test_", "def facet_", 1)])
            )
            pad, keywords = indent + "    ", []
            for i, deco in enumerate(params):
                need_cases = True
                names, values = (ast.get_source_segment(source, a) for a in deco.args[:2])
                out.append(f"{pad}for p{i} in cases({names}, {values}):")
                pad += "    "
                keywords.append(f"**p{i}")
            name = node.name.replace("test_", "facet_", 1)
            out.append(f"{pad}with facet({', '.join(['request', *static])}) as get:")
            call = [f"{a}={a}" if a in static else f'{a}=get("{a}")' for a in args]
            prefix = "self." if cls else ""
            out.append(f"{pad}    {prefix}{name}({', '.join(call + keywords)})")
        end = members[-1][0].end_lineno
        edits.append((end, end, out))
    if not merged:
        print("nothing to merge")
        return
    for start, end, new in sorted(edits, key=lambda e: e[:2], reverse=True):
        rows[start:end] = new
    imports = [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
    at = imports[-1].end_lineno if imports else 0
    rows.insert(at, f"from tests.facets import {'cases, facet' if need_cases else 'facet'}")
    if not any(
        isinstance(n, ast.Import) and "pytest" in [a.name for a in n.names] for n in imports
    ):
        rows.insert(at, "import pytest")
    path.write_text("\n".join(rows), encoding="utf-8", newline="\n")
    print(f"merged {merged} tests; now run ruff check --fix, ruff format and {file}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("measure", help="run the default tests with per-test coverage")
    sub.add_argument("-n", "--workers", default="auto")
    sub.add_argument("pytest_args", nargs="*")
    sub = commands.add_parser("rank", help="list the tests to move, cheapest loss first")
    sub.add_argument("--out", type=Path, default=OUT, help="directory `measure` wrote")
    sub.add_argument("--max-loss", type=float, default=1.0, help="coverage points (default 1)")
    sub.add_argument("--seconds", type=float, help="stop after this many test seconds")
    sub.add_argument("--keep", action="append", default=[], help="node id prefix that never moves")
    sub = commands.add_parser("mark", help="add the sweep mark to the picked tests")
    sub.add_argument("picks")
    sub = commands.add_parser("merge", help="merge a file's plain tests into one facet test")
    sub.add_argument("file")
    args = parser.parse_args(argv)
    if args.command == "measure":
        return measure(args)
    if args.command == "rank":
        rank_command(args)
    elif args.command == "mark":
        mark(args.picks)
    else:
        merge(args.file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
