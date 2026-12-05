"""Shape of the parity fixtures generated once from the schema-1 pipeline (compared in Task 9)."""

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "rule_parity.json"
GRID = ["Rescue Line 2026", "Rescue Line Entry 2026", "Rescue Line 2024"]
GRID += ["Rescue Maze 2026", "Rescue Maze 2024"]
SIMS = ["Rescue Simulation 2026", "Rescue Simulation 2024"]


@pytest.fixture(scope="module")
def data():
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def test_the_parity_fixture_file_has_enough_runs_per_rule_set(data):
    assert data["generated_from"]
    assert set(data["sets"]) == {*GRID, *SIMS}
    for name, entry in data["sets"].items():
        runs = entry["runs"]
        assert len(runs) >= 300, name
        assert all("expected" in run for run in runs), name
        if name in GRID:
            assert len(entry["maps"]) >= 12, name
            kept = sum(run["expected"] != "refused" for run in runs)
            assert kept >= len(runs) * 0.8, name
            assert all(0 <= run["map"] < len(entry["maps"]) for run in runs), name
        else:
            assert entry["maps"] == [] and all(run["map"] is None for run in runs), name
