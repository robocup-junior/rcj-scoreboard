"""Shrink the default test run (docs/TESTING.md): measure it, rank the tests to move, mark them.

uv run python scripts/test_cost.py measure [-- PYTEST ARGS]   per-test time and line coverage
uv run python scripts/test_cost.py rank > picks.tsv           tests to move to the sweep tier
uv run python scripts/test_cost.py mark picks.tsv             add @pytest.mark.sweep to each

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

APPS = ["core", "soccer", "rescue", "documents", "inspection", "interviews"]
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
    args = parser.parse_args(argv)
    if args.command == "measure":
        return measure(args)
    if args.command == "rank":
        rank_command(args)
    else:
        mark(args.picks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
