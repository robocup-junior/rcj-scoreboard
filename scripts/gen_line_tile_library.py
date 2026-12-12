"""One-off: write rescue/maps/tile_library/rcj-line-tiles.json from the Line map editor's tile data.

Reads static/js/rescue_map_tiles.js (the committee's tiles, as the editor has them today) and
checks each picture exists under static/images/rescue/line/tiles/. A tile's name is its picture's
file name without ``.png``. ``gaps``, ``intersections`` and ``seesaw`` become the attributes
``gap``, ``intersection`` and ``seesaw`` (a zero is left out); ``paths`` is copied as it is.

    python scripts/gen_line_tile_library.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "static/js/rescue_map_tiles.js"
PICTURES = ROOT / "static/images/rescue/line/tiles"
TARGET = ROOT / "rescue/maps/tile_library/rcj-line-tiles.json"
#: The editor's attribute of a tile -> the element type id of the rule sets.
ATTRS = {"gaps": "gap", "intersections": "intersection", "seesaw": "seesaw"}
RULE_SETS = ["Rescue Line 2026", "Rescue Line Entry 2026"]


def tiles() -> list[dict]:
    text = SOURCE.read_text(encoding="utf-8")
    out = []
    for raw in json.loads(text[text.index("[") : text.rindex("]") + 1]):
        if not (PICTURES / raw["image"]).is_file():
            raise SystemExit(f"{raw['image']} is not under {PICTURES}")
        attrs = {to: raw[key] for key, to in ATTRS.items() if raw.get(key)}
        out.append(
            {
                "name": raw["image"].removesuffix(".png"),
                "image": raw["image"],
                "attrs": attrs,
                "paths": raw.get("paths") or {},
            }
        )
    return out


def main() -> None:
    rows = tiles()
    if len({r["name"] for r in rows}) != len(rows):
        raise SystemExit("two tiles share a picture")
    lines = ",\n".join("    " + json.dumps(r, separators=(", ", ": ")) for r in rows)
    TARGET.write_text(
        '{\n  "format": "rcj-line-tiles",\n  "version": 1,\n'
        f'  "rule_sets": {json.dumps(RULE_SETS)},\n  "tiles": [\n{lines}\n  ]\n}}\n',
        encoding="utf-8",
    )
    print(f"{len(rows)} tiles -> {TARGET.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
