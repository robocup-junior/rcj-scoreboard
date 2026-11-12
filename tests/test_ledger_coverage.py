"""``scripts/ledger-coverage.py``: checklists, browser-test markers and the decision ledger agree.

The real checklists live outside the repo (``~/scoreboard-meeting/ledger/checklists``); that
test is skipped where the folder is absent (CI). The synthetic tests run everywhere.
"""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ledger-coverage.py"
spec = importlib.util.spec_from_file_location("ledger_coverage", SCRIPT)
coverage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coverage)

ROOT = Path(__import__("os").environ.get("LEDGER_ROOT", Path.home() / "scoreboard-meeting"))


def _world(tmp_path, *, frag_hash=None, test="pending", ledger_cell="DO-05"):
    frag = tmp_path / "mock" / "frag-X.html"
    frag.parent.mkdir(parents=True)
    frag.write_text("<p>drawn</p>")
    digest = frag_hash or hashlib.sha256(frag.read_bytes()).hexdigest()
    (tmp_path / "ledger" / "checklists").mkdir(parents=True)
    (tmp_path / "ledger" / "ledger.json").write_text(
        json.dumps(
            [
                {"id": "DO-05", "status": "DECIDED-TO-BUILD", "task_ids": "W3-Z1"},
                {"id": "DO-06", "status": "DECIDED-TO-BUILD", "task_ids": "W3-Z1"},
                {"id": "DO-07", "status": "DECIDED-TO-BUILD", "task_ids": "W3-Z2"},
            ]
        )
    )
    (tmp_path / "2026-11-07" / "design").mkdir(parents=True)
    (tmp_path / "2026-11-07" / "design" / "PLAN-WAVE3.md").write_text(
        "**W3-Z1. A.** *Mockup checklist:* `ABC.md`. *Browser tests:* x\n"
        "**W3-Z2. B.** *Mockup checklist:* `NOPE.md`. *Browser tests:* x\n"
    )
    (tmp_path / "ledger" / "checklists" / "ABC.md").write_text(
        f"# ABC\n- Fragment: `mock/frag-X.html` sha256 `{digest}`\n- Approved by: X-1 a\n\n"
        "| Check | Step | Expected | Mockup ref | Ledger | Test |\n|---|---|---|---|---|---|\n"
        f"| CK-ABC-01 | press it | it opens | frag-X.html | {ledger_cell} | {test} |\n"
    )
    return tmp_path


def test_clean_world_has_only_the_waiting_warning(tmp_path):
    root = _world(tmp_path, ledger_cell="DO-05, DO-06")
    errors, warnings, stats = coverage.check(root, repo=root)
    assert errors == []
    assert stats["lines"] == 1 and stats["pending"] == 1
    assert any("NOPE" in w and "DO-07" in w for w in warnings)
    assert coverage.check(root, repo=root, strict=True)[
        0
    ]  # strict: the unwritten checklist is an error


def test_changed_fragment_fails(tmp_path):
    root = _world(tmp_path, frag_hash="0" * 64, ledger_cell="DO-05, DO-06")
    errors, _, _ = coverage.check(root, repo=root)
    assert any("changed (sha256 differs" in e for e in errors)


def test_row_without_a_line_fails(tmp_path):
    root = _world(tmp_path)  # DO-06 has no line and no NO-UI entry
    errors, _, _ = coverage.check(root, repo=root)
    assert any("DO-06" in e for e in errors)
    (root / "ledger" / "checklists" / "NO-UI.tsv").write_text("DO-06\tno screen: data only\n")
    assert coverage.check(root, repo=root)[0] == []


def test_unknown_ledger_id_and_missing_test_fail(tmp_path):
    root = _world(
        tmp_path, test="test_nothing.py::test_ck_abc_01", ledger_cell="DO-05, DO-06, ZZ-9"
    )
    errors, _, _ = coverage.check(root, repo=root)
    assert any("unknown ledger row ZZ-9" in e for e in errors)
    assert any("not 'pending' or a test in tests/browser" in e for e in errors)


@pytest.mark.skipif(
    not (ROOT / "ledger" / "checklists").is_dir(), reason="checklists live outside the repo"
)
def test_real_checklists_are_covered_and_frozen():
    errors, _warnings, stats = coverage.check(ROOT)
    assert errors == []
    assert stats["checklists"] >= 1
