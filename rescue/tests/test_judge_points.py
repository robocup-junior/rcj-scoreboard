"""The rows of a score breakdown the judge's Review and the captain are shown."""

import json
from pathlib import Path

from core.rule_graph.evaluate import evaluate
from rescue.judge import points

RULES = json.loads((Path(__file__).parents[1] / "rules/library/rcj-rule-sets.json").read_text())[
    "rule_sets"
]
LINE = next(r for r in RULES if r["name"] == "Rescue Line 2026")["definition"]


def shown(**values):
    stretches = [{"tiles": 3, "lop": 1}]
    result = evaluate(
        LINE,
        {
            "in_gap": [{"done": True}],
            "in_stretches": stretches,
            "list1": [{"tiles": 2, "lop": 0}],
            **values,
        },
    )
    return {r["label"]: r["value"] for r in points.rows(LINE, result.breakdown)}


def test_only_rows_that_give_points_are_listed_and_the_stretches_are_one_row():
    rows = shown(in_exit=False)
    # no count ("Lack of progress", "Add", "Sum"), no exit bonus without the exit
    assert rows == {
        "Gap points": 10,
        "Tiles between checkpoints": 19,  # 3 tiles x 3 points + 2 tiles x 5
        "Points from elements": 29,
        "Score before the multiplier": 34,
    }


def test_a_reached_exit_lists_its_bonus_with_what_lack_of_progress_took_off():
    rows = shown(in_exit=True)
    assert (rows["Exit bonus"], rows["Minus 5 per lack of progress"]) == (55, -5)
    assert "Not below 0" not in rows and "Only with the exit" not in rows  # passed on unchanged
