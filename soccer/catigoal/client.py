"""Read-only fetch of CatiGoal's public DRF feed.

Uses stdlib urllib (no new dependency) because Part 1 only issues GETs.
The later push-back phase, which needs Django session + CSRF, is the place
to introduce ``requests`` if desired.
"""

import json
import urllib.request
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://catigoal.com"


class CatigoalError(Exception):
    """Raised when a CatiGoal endpoint is unreachable or returns bad JSON."""


@dataclass(frozen=True)
class RawFeed:
    slug: str
    base_url: str
    matches_payload: dict
    leagues_payload: dict


def _get_json(url, *, opener, timeout):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except OSError as exc:  # URLError/HTTPError/socket timeout all subclass OSError
        raise CatigoalError(f"Failed to fetch {url}: {exc}") from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise CatigoalError(f"Non-JSON response from {url}") from exc


def fetch_feed(slug, *, base_url=DEFAULT_BASE_URL, opener=None, timeout=30):
    """Fetch the matches + leagues payloads for ``slug``. Returns a RawFeed."""
    opener = opener or urllib.request.build_opener()
    base = base_url.rstrip("/")
    matches = _get_json(
        f"{base}/rest/v1/{slug}/matches?format=json", opener=opener, timeout=timeout
    )
    leagues = _get_json(
        f"{base}/rest/v1/{slug}/leagues?format=json", opener=opener, timeout=timeout
    )
    return RawFeed(slug=slug, base_url=base, matches_payload=matches, leagues_payload=leagues)
