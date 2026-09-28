"""Cached CatiGoal feed fixtures, optionally edited before parsing."""

import json
from pathlib import Path

from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "catigoal"
SLUGS = ["RCJI25", "RCJE26", "RCJE2025"]


def load_payload(slug, resource):
    """A fresh parsed copy of the ``matches`` or ``leagues`` payload."""
    name = f"{slug}.json" if resource == "matches" else f"{slug}_leagues.json"
    return json.loads((FIXTURE_DIR / name).read_text())


def raw_feed(slug, *, edit_matches=None, edit_leagues=None):
    """The fixture feed; ``edit_*`` callbacks may mutate the payload dicts in place."""
    matches, leagues = load_payload(slug, "matches"), load_payload(slug, "leagues")
    for edit, payload in ((edit_matches, matches), (edit_leagues, leagues)):
        if edit:
            edit(payload)
    return RawFeed(
        slug=slug, base_url="https://catigoal.com", matches_payload=matches, leagues_payload=leagues
    )


def feed(slug, **edits):
    return parse_feed(raw_feed(slug, **edits))


def fake_fetch(slug, **kwargs):
    """Drop-in for ``fetch_feed`` that serves the fixtures."""
    return raw_feed(slug)
