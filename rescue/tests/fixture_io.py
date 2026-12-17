"""Reading and writing the editor-core fixtures (``rescue/tests/fixtures/*.json``), and the one runner
of a placement case both placement test files and the browser parity test share.

A fixture file holds its map documents with ``"types": "<name>"``: the element type lists are kept
once under ``type_sets`` (they are the same in nearly every case) and ``load`` puts them back. One
case is one line, so a change to one case is one line in a diff. ``scripts/gen_rescue_fixtures.py``
rewrites the files from the Python side.
"""

import copy
import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def _expand(node, type_sets):
    if isinstance(node, dict):
        return {
            k: type_sets[v] if k == "types" and isinstance(v, str) else _expand(v, type_sets)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_expand(v, type_sets) for v in node]
    return node


def read_raw(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


def load(name: str) -> dict:
    """The fixture with every ``"types": "<name>"`` replaced by its list."""
    data = read_raw(name)
    return _expand({k: v for k, v in data.items() if k != "type_sets"}, data.get("type_sets", {}))


def write(name: str, data: dict) -> None:
    """The file as it is kept: each top-level entry on its own line, each case on one line."""
    parts = []
    for key, value in data.items():
        if key == "cases" or key == "docs":
            body = ",\n".join("    " + _line(c) for c in value)
            parts.append(f"  {json.dumps(key)}: [\n{body}\n  ]")
        elif key == "type_sets":
            body = ",\n".join(f"    {json.dumps(k)}: {_line(v)}" for k, v in value.items())
            parts.append(f'  "type_sets": {{\n{body}\n  }}')
        else:
            parts.append(f"  {json.dumps(key)}: {_line(value)}")
    (FIXTURES / f"{name}.json").write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")


def _line(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def maze_ops() -> dict:
    from rescue.maps import maze_placement as placement

    return {
        "place": placement.place,
        "remove": placement.remove,
        "set_floor_change": placement.set_floor_change,
        "set_wall": placement.set_wall,
    }


def line_ops(palette: dict) -> dict:
    from rescue.maps import line_placement as placement

    return {
        "place_tile": lambda d, *a: placement.place_tile(d, palette, *a),
        "rotate_tile": placement.rotate_tile,
        "remove_tile": placement.remove_tile,
        "set_start": placement.set_start,
        "clear_start": placement.clear_start,
        "mirror_tile": placement.mirror_tile,
        "place_element": placement.place_element,
        "remove_element": placement.remove_element,
        "set_wall": placement.set_wall,
    }


def canon(part):
    """A list part compared without its order (elements, tiles, walls)."""
    return (
        sorted(part, key=lambda e: json.dumps(e, sort_keys=True))
        if isinstance(part, list)
        else part
    )


def placement_result(case: dict, ops: dict):
    """Run a placement case on a copy of its document: ``("error", sentence)`` when it is refused,
    else ``("doc", the document after)``."""
    from rescue.maps.elements import PlacementError

    doc = copy.deepcopy(case["doc"])
    try:
        ops[case["op"]](doc, *case["args"])
    except PlacementError as refused:
        return "error", str(refused)
    return "doc", doc


def check_placement_case(case: dict, ops: dict) -> None:
    """The refusal sentence, or every part of the document the case lists, as the case says."""
    kind, got = placement_result(case, ops)
    expect = case["expect"]
    if "error" in expect:
        assert (kind, got) == ("error", expect["error"])
        return
    assert kind == "doc", got
    for key, wanted in expect["doc"].items():
        assert canon(got[key]) == canon(wanted), key
