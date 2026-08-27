"""Helpers for loading the cached CatiGoal feed fixtures in tests."""

import json
from pathlib import Path

from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "catigoal"
SLUGS = ["RCJI25", "RCJE26", "RCJE2025"]


def load_payload(slug, resource):
    """resource is 'matches' or 'leagues'. Returns the parsed dict."""
    name = f"{slug}.json" if resource == "matches" else f"{slug}_leagues.json"
    return json.loads((FIXTURE_DIR / name).read_text())


def parsed_feed(slug):
    """Parse the cached fixture payloads for ``slug`` into a feed."""
    return parse_feed(
        RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=load_payload(slug, "leagues"),
        )
    )
