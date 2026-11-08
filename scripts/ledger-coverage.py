#!/usr/bin/env python3
"""Join the mockup checklists, the browser-test ledger markers and the decision ledger.

Checklists live outside the repo, in ``<root>/ledger/checklists/*.md`` (root: ``--root``,
``$LEDGER_ROOT``, else ``~/scoreboard-meeting``). Format (FRONTEND-ARCHITECTURE section 6):

    # <NAME> checklist
    - Fragment: `2026-11-05/page11/frag-CAL.html` sha256 `<64 hex>`      (one line per fragment;
    - Approved by: CAL-2 a; CAL-11 b (note)                               ``none`` for no drawing)

    | Check | Step | Expected | Mockup ref | Ledger | Test |
    | CK-<NAME>-NN | what the tester does | what the mockup shows | frag-x.html #id | ID, ID | pending |

Errors (exit 1): a malformed checklist or line; a fragment whose current sha256 differs from the
header (a frozen mockup changed); a ``Test`` cell that is neither ``pending`` nor an existing
``file.py::test_name`` in tests/browser; a Ledger id missing from ledger.json; a ``ledger`` marker
naming an unknown id; a ``test_ck_*`` test that matches no checklist line; a DECIDED-TO-BUILD (or
later) ledger row whose UI task names a checklist file that exists but has no line (or entry in
``checklists/NO-UI.tsv``: ``id<TAB>reason``) for the row. A UI task is a PLAN-WAVE3 task whose
"Mockup checklist" names a ``NAME.md``. Where that file does not exist yet, the rows are only
listed (warnings); ``--strict`` makes them errors.
"""

import argparse
import ast
import hashlib
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LIVE = {"DECIDED-TO-BUILD", "BUILT-UNVERIFIED", "DONE-VERIFIED"}
LINE_ID = re.compile(r"^CK-([A-Z0-9-]+)-(\d{2,3})$")
FRAGMENT = re.compile(r"^- Fragment:\s*(?:`([^`]+)`\s+sha256\s+`([0-9a-f]{64})`|none\b.*)$")
TASK = re.compile(r"^\*\*(W3-[A-Za-z0-9]+)\.")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_checklist(path: Path):
    """-> (fragments [(relpath, hash)], approved, lines [dict], problems)."""
    problems, fragments, approved, lines = [], [], None, []
    name = path.stem
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        where = f"{path.name}:{n}"
        if raw.startswith("- Fragment:"):
            m = FRAGMENT.match(raw.strip())
            if not m:
                problems.append(f"{where}: bad Fragment header (want `path` sha256 `hex` or none)")
            elif m.group(1):
                fragments.append((m.group(1), m.group(2)))
        elif raw.startswith("- Approved by:"):
            approved = raw.split(":", 1)[1].strip()
        elif raw.startswith("| CK-"):
            cells = [c.strip() for c in raw.strip().strip("|").split("|")]
            if len(cells) != 6:
                problems.append(f"{where}: {len(cells)} cells, want 6 (a '|' inside a cell?)")
                continue
            m = LINE_ID.match(cells[0])
            if not m or m.group(1) != name.upper():
                problems.append(f"{where}: id {cells[0]!r} should look like CK-{name.upper()}-01")
            lines.append(
                dict(
                    zip(("id", "step", "expected", "ref", "ledger", "test"), cells, strict=True),
                    at=where,
                )
            )
    if approved is None:
        problems.append(f"{path.name}: no '- Approved by:' header line")
    if not fragments and not any(
        raw.startswith("- Fragment: none") for raw in path.read_text(encoding="utf-8").splitlines()
    ):
        problems.append(f"{path.name}: no '- Fragment:' header line")
    if not lines:
        problems.append(f"{path.name}: no checklist lines")
    return fragments, approved, lines, problems


def browser_tests(repo: Path):
    """-> ({file::name}, {ledger ids per test}, {test name: file})"""
    found, marks = set(), {}
    for py in sorted((repo / "tests" / "browser").glob("test_*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                key = f"{py.name}::{node.name}"
                found.add(key)
                ids = []
                for dec in node.decorator_list:
                    if (
                        isinstance(dec, ast.Call)
                        and isinstance(dec.func, ast.Attribute)
                        and dec.func.attr == "ledger"
                    ):
                        ids += [a.value for a in dec.args if isinstance(a, ast.Constant)]
                marks[key] = ids
    return found, marks


def ui_tasks(plan: Path):
    """-> {task id: [checklist names]} for plan tasks whose Mockup checklist names NAME.md."""
    tasks, current = {}, None
    if not plan.exists():
        return tasks
    for raw in plan.read_text(encoding="utf-8").splitlines():
        m = TASK.match(raw)
        if m:
            current = m.group(1)
        if current and "*Mockup checklist:*" in raw:
            text = raw.split("*Mockup checklist:*", 1)[1]
            text = re.split(r"\*Browser tests:\*", text)[0]
            names = re.findall(r"`([A-Z0-9-]+)\.md`", text)
            if names:
                tasks[current] = names
    return tasks


def check(root: Path, repo: Path = REPO, strict: bool = False):
    """-> (errors, warnings, stats)"""
    errors, warnings = [], []
    ledger = {r["id"]: r for r in json.loads((root / "ledger" / "ledger.json").read_text())}
    folder = root / "ledger" / "checklists"
    files = sorted(folder.glob("*.md"))
    tests, marks = browser_tests(repo)
    all_lines, covered = {}, set()
    for path in files:
        fragments, _approved, lines, problems = parse_checklist(path)
        errors += problems
        for rel, want in fragments:
            frag = root / rel
            if not frag.exists():
                errors.append(f"{path.name}: fragment {rel} does not exist")
            elif sha256(frag) != want:
                errors.append(
                    f"{path.name}: fragment {rel} changed (sha256 differs from the header)"
                )
        seen = set()
        for line in lines:
            if line["id"] in seen:
                errors.append(f"{line['at']}: duplicate {line['id']}")
            seen.add(line["id"])
            all_lines[line["id"]] = line
            if line["test"] != "pending" and line["test"] not in tests:
                errors.append(
                    f"{line['at']}: {line['id']} Test cell {line['test']!r} is not 'pending' or a test in tests/browser"
                )
            if line["ledger"] not in ("-", ""):
                for rid in re.split(r"[,\s]+", line["ledger"]):
                    if not rid:
                        continue
                    covered.add(rid)
                    if rid not in ledger:
                        errors.append(f"{line['at']}: {line['id']} names unknown ledger row {rid}")
    for key, ids in marks.items():
        for rid in ids:
            if rid not in ledger:
                errors.append(f"{key}: ledger marker names unknown row {rid}")
        test_name = key.split("::")[1]
        m = re.match(r"test_ck_([a-z0-9_]+?)_(\d{2,3})(?:_|$)", test_name)
        if m:
            cid = f"CK-{m.group(1).replace('_', '-').upper()}-{m.group(2)}"
            if cid not in all_lines:
                errors.append(f"{key}: no checklist line {cid}")
    no_ui = {}
    no_ui_file = folder / "NO-UI.tsv"
    if no_ui_file.exists():
        for raw in no_ui_file.read_text(encoding="utf-8").splitlines():
            if raw.strip() and not raw.startswith("#"):
                rid, _, reason = raw.partition("\t")
                if rid not in ledger:
                    errors.append(f"NO-UI.tsv: unknown ledger row {rid}")
                elif not reason.strip():
                    errors.append(f"NO-UI.tsv: {rid} has no reason")
                no_ui[rid] = reason
    have = {p.stem for p in files}
    tasks = ui_tasks(root / "2026-11-07" / "design" / "PLAN-WAVE3.md")
    waiting = {}
    for row in ledger.values():
        if row["status"] not in LIVE:
            continue
        mine = [t for t in re.split(r"[,\s]+", row.get("task_ids", "")) if t in tasks]
        if not mine or row["id"] in covered or row["id"] in no_ui:
            continue
        names = {n for t in mine for n in tasks[t]}
        if names & have:
            errors.append(
                f"ledger row {row['id']} (task {','.join(mine)}) has no line in {sorted(names & have)} and no NO-UI.tsv entry"
            )
        else:
            waiting.setdefault(",".join(sorted(names)), []).append(row["id"])
    for names, rows in sorted(waiting.items()):
        msg = f"checklist {names}.md not written yet: {len(rows)} UI rows wait ({', '.join(rows[:6])}{'...' if len(rows) > 6 else ''})"
        (errors if strict else warnings).append(msg)
    pending = sum(1 for line in all_lines.values() if line["test"] == "pending")
    stats = {"checklists": len(files), "lines": len(all_lines), "pending": pending}
    return errors, warnings, stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--root", default=os.environ.get("LEDGER_ROOT", str(Path.home() / "scoreboard-meeting"))
    )
    ap.add_argument(
        "--strict", action="store_true", help="rows of checklists not written yet are errors"
    )
    args = ap.parse_args(argv)
    errors, warnings, stats = check(Path(args.root), REPO, args.strict)
    for w in warnings:
        print("warning:", w)
    for e in errors:
        print("ERROR:", e)
    print(
        f"{stats['checklists']} checklists, {stats['lines']} lines ({stats['pending']} pending), "
        f"{len(errors)} errors, {len(warnings)} warnings"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
