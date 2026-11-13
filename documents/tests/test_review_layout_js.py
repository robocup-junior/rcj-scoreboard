"""The review page's layout helpers (static/js/review_layout.js) run in node: matching a rubric
section to a document section by title, and keeping the divider inside the window."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def test_section_matching_and_divider_limits():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = Path(__file__).parent / "js" / "review_layout.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    state = json.loads(result.stdout)
    assert state["numbered"] == "robot design"
    assert state["spaced"] == "robot design"
    assert state["dotted"] == "testing"
    assert state["bareDot"] == "testing"
    assert state["roman"] == "software"
    assert state["word"] == "civil engineering"  # a word of roman letters is not a number
    assert state["empty"] == "" and state["onlyNumber"] == ""
    assert state["matched"] == "b1"
    assert state["firstWins"] == "b2"  # two equal normalised titles: the first block listed
    assert state["none"] is None and state["noBlocks"] is None
    assert state["emptyTitle"] is None and state["emptyAfterNormalising"] is None
    assert state["low"] == 280 and state["high"] == 720 and state["inside"] == 500
    assert state["custom"] == 100
    assert state["narrow"] == 250  # too narrow for two panes: halfway
    # The divider always reports its position: halfway when nothing is saved, Home/End/arrows move it.
    assert state["fresh"] == {
        "aria-valuenow": "500",
        "aria-valuemin": "280",
        "aria-valuemax": "720",
        "var": "500px",
    }
    assert (state["home"], state["end"], state["left"]) == ("280", "720", "704")
    assert state["saved"] == "704"
    assert state["remembered"]["now"] == "704"  # the saved width is used on the next visit
    narrow = state[
        "narrowDivider"
    ]  # too narrow for two panes: the value stays inside its own range
    assert narrow["aria-valuemin"] == narrow["aria-valuemax"] == narrow["aria-valuenow"] == "200"
