"""Read-only fetch of CatiGoal's public JSON feed (stdlib urllib; GETs only)."""

import json
import urllib.request
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://catigoal.com"


class CatigoalError(Exception):
    """A CatiGoal endpoint was unreachable, returned bad JSON, or a malformed feed."""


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
    except OSError as exc:  # URLError/HTTPError/timeouts all subclass OSError
        raise CatigoalError(f"Failed to fetch {url}: {exc}") from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise CatigoalError(f"Non-JSON response from {url}") from exc


def fetch_feed(slug, *, base_url=DEFAULT_BASE_URL, opener=None, timeout=30):
    opener = opener or urllib.request.build_opener()
    base = base_url.rstrip("/")
    payloads = [
        _get_json(f"{base}/rest/v1/{slug}/{resource}?format=json", opener=opener, timeout=timeout)
        for resource in ("matches", "leagues")
    ]
    return RawFeed(
        slug=slug, base_url=base, matches_payload=payloads[0], leagues_payload=payloads[1]
    )
