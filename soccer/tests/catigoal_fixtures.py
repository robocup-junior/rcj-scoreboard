"""Cached CatiGoal feed fixtures, optionally edited before parsing."""

import json
import re
from pathlib import Path

from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "catigoal"
SLUGS = ["RCJI25", "RCJE26", "RCJE2025"]


def load_payload(slug, resource):
    """A fresh parsed copy of the ``matches`` or ``leagues`` payload."""
    name = f"{slug}.json" if resource == "matches" else f"{slug}_leagues.json"
    return json.loads((FIXTURE_DIR / name).read_text())


def trim_matches(payload, keep=()):
    """Cut the matches payload to about a dozen rows: the first row of each stage family
    (``SwissR3`` and ``SwissR1`` are one; so are ``Interview 2`` and ``Interview 1``), match 1,
    the first bye, and the numbers in ``keep``. What it drops: every later round of a stage, so a
    Swiss stage keeps one round, and every other row of a group or interview block, so rows of
    one shape that need a special case (a jury-only interview, a second group, an empty bracket
    slot) must be named in ``keep``. A full-size import costs hundreds of rows per test; only
    the smoke and counting tests need that."""
    chosen, seen = set(keep) | {1}, set()
    for row in payload["matches"]:
        family = (row["league"], re.sub(r"[\s\d]+$", "", row["league_stage"]))
        is_bye = bool(row.get("team1")) and not row.get("team2")
        if family not in seen or (is_bye and "bye" not in seen):
            seen.add(family)
            chosen.add(row["number"])
            if is_bye:
                seen.add("bye")
    payload["matches"] = [row for row in payload["matches"] if row["number"] in chosen]


def raw_feed(slug, *, full=False, keep=(), edit_matches=None, edit_leagues=None):
    """The trimmed fixture feed (``full=True``: all of it, for the smoke imports); ``keep`` adds
    match numbers to the trimmed set, and ``edit_*`` callbacks may mutate the payload dicts in
    place (after the trim)."""
    matches, leagues = load_payload(slug, "matches"), load_payload(slug, "leagues")
    if not full:
        trim_matches(matches, keep)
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
