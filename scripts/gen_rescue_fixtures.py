"""Rewrite the expected values of the editor-core fixtures (``rescue/tests/fixtures``) from the
Python side: the Line route and evacuation zone of each map, the pairs of a map that do not meet.
The maps in the files are written by hand; this script runs them through the Python and writes what
it gives, so ``git diff`` shows what a change of the Python did to the expectations (review that,
then commit).
The pytest files and the browser twin (``tests/browser/test_rescue_editor_parity.py``) are checked
against the files.

    uv run python scripts/gen_rescue_fixtures.py

``maze_placement``, ``line_placement`` and ``marker_snap`` are rules of the browser code alone: their
expected values are written by hand.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "rcj_scoreboard.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "x")

import django  # noqa: E402

django.setup()

from rescue.maps import line_route, line_zone, path_checks  # noqa: E402
from rescue.tests import fixture_io  # noqa: E402


def regenerate(name: str, rewrite) -> None:
    """``rewrite(raw case, expanded case)``: the case with its expected values replaced."""
    raw, full = fixture_io.read_raw(name), fixture_io.load(name)
    key = "docs" if name == "line_neighbours" else "cases"
    raw[key] = [rewrite(r, f) for r, f in zip(raw[key], full[key], strict=True)]
    fixture_io.write(name, raw)


def main() -> None:
    regenerate("line_route", lambda raw, full: {**raw, "route": line_route.route(full["doc"])})
    regenerate(
        "line_zone",
        lambda raw, full: {
            **raw,
            "tiles": sorted(f"{x},{y},{z}" for x, y, z in line_zone.tiles(full["doc"])),
        },
    )
    regenerate(
        "line_neighbours",
        lambda raw, full: {
            **raw,
            "mismatches": [
                [list(a), list(b), s] for a, b, s in path_checks.mismatched_pairs(full["doc"])
            ],
        },
    )


if __name__ == "__main__":
    main()
