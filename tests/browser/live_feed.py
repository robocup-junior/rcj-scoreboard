"""A stand-in for the server's WebSocket with live scores."""

import json
import time


class Feed:
    """The server's end of a page's live scores WebSocket (the ``feed`` fixture)."""

    def __init__(self, page):
        self.page, self.sockets, self.ahead = page, [], 0

    def now(self):
        return int(time.time() * 1000) + self.ahead

    def say(self, **message):
        self.sockets[-1].send(json.dumps({"now": self.now(), **message}))

    def pass_time(self, ms):
        """Both ends' clocks jump; the page needs ``page.clock.install()``."""
        self.ahead += ms
        self.page.clock.fast_forward(ms)


def state(feed, match, **over):
    now = feed.now()
    return {
        "id": match.pk,
        "home": 2,
        "away": 1,
        "stage": "first_half",
        "ms": 65_000,
        "left": 535_000,
        "down": False,
        "running": True,
        "as_of": now,
        "seen": now,
        "final": None,
        **over,
    }


def connected(page, feed, count=1):
    deadline = time.monotonic() + 10
    while len(feed.sockets) < count and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert len(feed.sockets) == count
