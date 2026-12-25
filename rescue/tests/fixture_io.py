"""Reading and writing the editor-core fixtures (``rescue/tests/fixtures/*.json``).

A fixture file holds its map documents with ``"types": "<name>"``: the element type lists are kept
once under ``type_sets`` (they are the same in nearly every case) and ``load`` puts them back. One
case is one line, so a change to one case is one line in a diff. ``scripts/gen_rescue_fixtures.py``
rewrites the files whose answers the Python gives.
"""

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
