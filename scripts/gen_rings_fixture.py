"""Write ``rescue/tests/fixtures/rings.json``: every pattern of the standard cognitive-target rule
(5 rings of 5 colours: 3,125) with the state :func:`rescue.maps.rings.rings_state` gives it. The
browser twin (``static/js/rescue_cognitive_rings.js``) is tested against the same file.

    uv run python scripts/gen_rings_fixture.py
"""

import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rescue.maps.rings import rings_state  # noqa: E402
from rescue.rules.layout.element_types import COGNITIVE_RINGS  # noqa: E402

OUT = ROOT / "rescue" / "tests" / "fixtures" / "rings.json"


def main() -> None:
    patterns = [
        ["".join(p), rings_state(p, COGNITIVE_RINGS)]
        for p in itertools.product(COGNITIVE_RINGS["colours"], repeat=COGNITIVE_RINGS["count"])
    ]
    data = {
        "about": "Every ring pattern of the standard rule and the state it gives: [pattern, state]. "
        "One letter per ring, innermost first.",
        "rule": COGNITIVE_RINGS,
        "patterns": patterns,
    }
    OUT.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
