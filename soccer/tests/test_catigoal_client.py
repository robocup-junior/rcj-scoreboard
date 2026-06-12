"""Client fetches leagues+matches from a CatiGoal-style endpoint (offline)."""

import io
import json

from soccer.catigoal.client import DEFAULT_BASE_URL, RawFeed, fetch_feed


class _FakeOpener:
    """Stand-in for urllib opener: records URLs, returns canned JSON bytes."""

    def __init__(self, by_url):
        self.by_url = by_url
        self.seen = []

    def open(self, req, timeout=None):  # req is a urllib.request.Request
        url = req.full_url
        self.seen.append(url)
        return io.BytesIO(json.dumps(self.by_url[url]).encode("utf-8"))


def test_fetch_feed_hits_both_endpoints_and_parses():
    base = DEFAULT_BASE_URL
    opener = _FakeOpener(
        {
            f"{base}/rest/v1/RCJI25/matches?format=json": {
                "tournament_name": "Salvador 2025",
                "matches": [{"number": 1}],
            },
            f"{base}/rest/v1/RCJI25/leagues?format=json": {
                "tournament_name": "Salvador 2025",
                "leagues": [{"abbrev": "OPEN"}],
            },
        }
    )

    feed = fetch_feed("RCJI25", opener=opener)

    assert isinstance(feed, RawFeed)
    assert feed.slug == "RCJI25"
    assert feed.matches_payload["matches"] == [{"number": 1}]
    assert feed.leagues_payload["leagues"] == [{"abbrev": "OPEN"}]
    assert opener.seen == [
        f"{base}/rest/v1/RCJI25/matches?format=json",
        f"{base}/rest/v1/RCJI25/leagues?format=json",
    ]


def test_fetch_feed_respects_custom_base_url():
    base = "https://example.test"
    opener = _FakeOpener(
        {
            f"{base}/rest/v1/X/matches?format=json": {"matches": []},
            f"{base}/rest/v1/X/leagues?format=json": {"leagues": []},
        }
    )
    feed = fetch_feed("X", base_url=base + "/", opener=opener)
    assert feed.base_url == base  # trailing slash stripped
