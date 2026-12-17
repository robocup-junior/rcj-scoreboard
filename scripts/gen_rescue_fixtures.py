"""Rewrite the expected values of the editor-core fixtures (``rescue/tests/fixtures``) from the
Python side: what each placement case must give, the Line route and evacuation zone of each map,
where a marker snaps, the pairs of a map that do not meet. The maps, operations and shapes in the
files are written by hand; this script runs them through the Python and writes what it gives, so
``git diff`` shows what a change of the Python did to the expectations (review that, then commit).
The pytest files and the browser twin (``tests/browser/test_rescue_editor_parity.py``) are checked
against the files.

    uv run python scripts/gen_rescue_fixtures.py

Cases the Python refuses with a sentence keep it as ``{"error": ...}``; a placement case lists the
parts of the document it asserts (``expect.doc``), and only those are rewritten.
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
from rescue.maps.tile_library import markers  # noqa: E402
from rescue.tests import fixture_io  # noqa: E402


def regenerate(name: str, rewrite) -> None:
    """``rewrite(raw case, expanded case)`` returns the case with its expected values replaced."""
    raw, full = fixture_io.read_raw(name), fixture_io.load(name)
    key = "docs" if name == "line_neighbours" else "cases"
    raw[key] = [rewrite(r, f, full) for r, f in zip(raw[key], full[key], strict=True)]
    fixture_io.write(name, raw)


def placement(ops_of):
    def rewrite(raw, full, data):
        kind, got = fixture_io.placement_result(full, ops_of(data))
        if kind == "error":
            return {**raw, "expect": {"error": got}}
        return {**raw, "expect": {"doc": {k: got[k] for k in raw["expect"]["doc"]}}}

    return rewrite


def main() -> None:
    regenerate("maze_placement", placement(lambda data: fixture_io.maze_ops()))
    regenerate("line_placement", placement(lambda data: fixture_io.line_ops(data["palette"])))
    regenerate(
        "line_route", lambda raw, full, data: {**raw, "route": line_route.route(full["doc"])}
    )
    regenerate(
        "line_zone",
        lambda raw, full, data: {
            **raw,
            "tiles": sorted(f"{x},{y},{z}" for x, y, z in line_zone.tiles(full["doc"])),
        },
    )
    regenerate("marker_snap", _snap)
    regenerate(
        "line_neighbours",
        lambda raw, full, data: {
            **raw,
            "mismatches": [
                [list(a), list(b), s] for a, b, s in path_checks.mismatched_pairs(full["doc"])
            ],
        },
    )


def _snap(raw, full, data):
    spot = markers.snap_marker(full["shapes"], full["pointer"])
    if spot is None:
        return {**raw, "expect": None}
    point = [round(v, 2) for v in spot["point"]]
    return {**raw, "expect": {"point": point, "angle": spot["angle"], "side": spot["side"]}}


if __name__ == "__main__":
    main()
