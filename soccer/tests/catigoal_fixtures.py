"""Helpers for loading the cached CatiGoal feed fixtures in tests."""

import json
from pathlib import Path

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "catigoal"
SLUGS = ["RCJI25", "RCJE26", "RCJE2025"]


def load_payload(slug, resource):
    """resource is 'matches' or 'leagues'. Returns the parsed dict."""
    name = f"{slug}.json" if resource == "matches" else f"{slug}_leagues.json"
    return json.loads((FIXTURE_DIR / name).read_text())
