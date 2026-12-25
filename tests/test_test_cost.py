"""scripts/test_cost.py: which tests `rank` picks, and what `mark` writes."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "test_cost.py"
spec = importlib.util.spec_from_file_location("test_cost_script", SCRIPT)
test_cost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(test_cost)


def test_rank_never_loses_more_lines_than_allowed_and_counts_shared_lines_once():
    # a.py lines as bits: `one` and `two` share line 1; `only` alone holds lines 2 and 3.
    lines = {
        "core/t.py::one[1]": {"a.py": 0b0010},
        "core/t.py::two": {"a.py": 0b0010},
        "core/t.py::only": {"a.py": 0b1100},
        "tests/t.py::helper": {},
    }
    cost = {"core/t.py::one[1]": 5.0, "core/t.py::two": 1.0, "core/t.py::only": 9.0}
    picks = test_cost.rank(lines, cost, {}, max_lost=0)
    # One of the two sharers may move (the slower one); the other is then the line's last holder.
    assert [(p[0], p[3]) for p in picks] == [("core/t.py::one", 0)]
    picks = test_cost.rank(lines, cost, {}, max_lost=2)
    assert [p[0] for p in picks] == ["core/t.py::one", "core/t.py::only"]
    assert picks[-1][4] == 2
    # A line that also runs at import time cannot be lost.
    assert len(test_cost.rank(lines, cost, {"a.py": 0b1110}, max_lost=0)) == 3


def test_mark_decorates_the_picked_functions_once(tmp_path):
    (tmp_path / "test_x.py").write_text(
        "from a import b\n\n\nclass TestA:\n    def test_one(self):\n        pass\n\n\n"
        "def test_two():\n    pass\n"
    )
    picks = tmp_path / "picks.tsv"
    picks.write_text("# header\ntest_x.py::TestA::test_one\t1\t2.0\t0\t0.00\n")
    test_cost.mark(picks, tmp_path)
    test_cost.mark(picks, tmp_path)
    marked = (tmp_path / "test_x.py").read_text()
    assert marked.count("    @pytest.mark.sweep\n    def test_one") == 1
    assert marked.count("sweep") == 1
    assert marked.startswith("import pytest\nfrom a import b\n")


def test_rank_does_not_offer_a_skipped_test():
    lines = {"core/t.py::skipped": {}, "core/t.py::ran": {}}
    picks = test_cost.rank(lines, {"core/t.py::ran": 1.0}, {}, max_lost=0)
    assert [p[0] for p in picks] == ["core/t.py::ran"]
