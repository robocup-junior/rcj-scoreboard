"""A stand-in for the server's live scores: the WebSocket, the stream and the answers from memory."""

import json
import time

NO_SOCKETS = """
window.WebSocket = class {
  constructor() {
    sessionStorage.tries = Number(sessionStorage.tries ?? 0) + 1;
    setTimeout(() => this.onclose({ code: 1006 }));
  }
  close() {}
};
"""

#: Replaces the browser's own event stream, which no test could keep open.
STREAMS = """
window.streams = [];
window.EventSource = class extends EventTarget {
  constructor(url) { super(); this.url = url; this.open = true; window.streams.push(this); }
  close() { this.open = false; }
};
"""


class Feed:
    """The server's end of a page's live scores (the ``feed`` fixture)."""

    def __init__(self, page):
        self.page, self.sockets, self.ahead = page, [], 0
        #: What a page that asks hears (None: nothing about any match), and how often it asked.
        self.states, self.asked, self.down = None, 0, False

    def now(self):
        return int(time.time() * 1000) + self.ahead

    def say(self, **message):
        self.sockets[-1].send(json.dumps({"now": self.now(), **message}))

    def answer(self):
        """For ``route.fulfill``; ``down`` makes the server fail."""
        self.asked += 1
        if self.down:
            return {"status": 503}
        known = {} if self.states is None else {"all": True}
        return {"json": {"now": self.now(), "states": self.states or []} | known}

    def block_sockets(self):
        """As behind a proxy that does not pass WebSockets on."""
        self.page.add_init_script(NO_SOCKETS + STREAMS)

    def tries(self):
        """How often the pages of this tab tried a WebSocket in spite of ``block_sockets``."""
        return self.page.evaluate("Number(sessionStorage.tries ?? 0)")

    def streams(self):
        """For each stream the page opened, whether it still is open."""
        return self.page.evaluate("window.streams.map((stream) => stream.open)")

    def stream(self, *, late=0, **message):
        text = json.dumps({"now": self.now() - late, **message})
        self.page.evaluate("(data) => window.streams.at(-1).onmessage({ data })", text)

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
