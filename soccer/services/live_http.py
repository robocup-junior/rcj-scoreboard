"""The live scores for a page whose WebSocket does not get through, because a proxy drops the
``Upgrade`` header or all places are taken: as server-sent events, or one answer each time it asks.

Both come from the memory of ``live_socket.hub`` and run in the event loop beside the WebSockets
(``rcj_scoreboard.asgi``). An open stream is a waiting task there: it holds no worker, no thread
and no database connection.
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import parse_qs

from core.ratelimit import Places, Requests, socket_client_ip
from soccer.services import live_push, live_socket

logger = logging.getLogger(__name__)

STREAM = "/live/stream/"
NOW = "/live/now/"
#: A WebSocket arrives at its own path as a plain request if a proxy dropped its ``Upgrade``.
PATHS = frozenset({live_socket.PATH, STREAM, NOW})

#: Streams per process, far fewer than WebSockets: they are for the proxy that nobody has set up,
#: and each takes two of the 768 or 1,024 connections that nginx has by default. When those are
#: used up, nginx refuses most visitors of the whole site. Further pages ask instead.
MAX_STREAMS = 150
MAX_STREAMS_PER_ADDRESS = 100
#: Answers for one address in ``ASKS.seconds`` and per process. Pages ask every 3 s, and the
#: visitors of a venue share one address: this is enough for 1,200 of them in each process.
MAX_ASKS_PER_ADDRESS = 4000
#: Seconds that a refusal takes, or whoever asks without end would be refused without end too:
#: 10,000 times a second in a test, which kept both processes busy.
REFUSAL = 1

streams = Places()
ASKS = Requests(seconds=10)
_warned = False


async def serve(scope, receive, send):
    if scope["path"] == live_socket.PATH:
        _warn_of_proxy(scope)
        await _answer(send, 426, headers=[(b"upgrade", b"websocket")])
        return
    if scope["method"] != "GET":
        await _answer(send, 405, headers=[(b"allow", b"GET")])
        return
    address = socket_client_ip(scope)
    if not ASKS.take(address, limit=MAX_ASKS_PER_ADDRESS):
        await asyncio.sleep(REFUSAL)
        await _answer(send, 429, headers=[(b"connection", b"close")])
        return
    query = parse_qs(scope["query_string"].decode("latin-1"))
    tournament = live_push.tournament_of_pass(query.get("pass", [""])[0])
    if scope["path"] == STREAM:
        await _stream(tournament, address, receive, send)
    elif tournament is None:
        await _answer(send, 403)
    elif await live_socket.hub.ready():
        await _answer(send, 200, live_socket.hub.current(tournament).encode())
    else:
        await _answer(send, 503)


async def _answer(send, status, body=b"", headers=()):
    start = [
        (b"content-type", b"application/json"),
        (b"content-length", b"%d" % len(body)),
        (b"cache-control", b"no-store"),
        *headers,
    ]
    await send({"type": "http.response.start", "status": status, "headers": start})
    await send({"type": "http.response.body", "body": body})


async def _stream(tournament, address, receive, send):
    """The hub's messages as events. The hub says something every 2 s, so a page soon knows that a
    proxy keeps them back, and no proxy takes the connection for idle."""
    if tournament is None:
        await _open_stream(send)
        await _expire(send)
        return
    if not await live_socket.hub.ready() or not streams.take(
        address, total=MAX_STREAMS, per_address=MAX_STREAMS_PER_ADDRESS
    ):
        await _answer(send, 503)
        return

    async def write(text):
        event = f"data: {text}\n\n".encode()
        await send({"type": "http.response.body", "body": event, "more_body": True})

    try:
        await _open_stream(send)
        end = await live_socket.follow(tournament, receive, write)
        if end == live_socket.EXPIRED:
            await _expire(send)
        elif end == live_socket.DROPPED:
            await send({"type": "http.response.body", "body": b""})
    finally:
        streams.give_back(address)


async def _open_stream(send):
    headers = [
        (b"content-type", b"text/event-stream; charset=utf-8"),
        (b"cache-control", b"no-store, no-transform"),
        (b"x-accel-buffering", b"no"),  # nginx passes each event on at once
    ]
    await send({"type": "http.response.start", "status": 200, "headers": headers})


async def _expire(send):
    """An event, as a page cannot see the status of a stream that is refused."""
    await send({"type": "http.response.body", "body": b"event: expired\ndata:\n\n"})


def _warn_of_proxy(scope):
    """Once per process: whoever runs the proxy does not see that anything is missing."""
    global _warned
    if not _warned and any(name == b"sec-websocket-key" for name, _ in scope["headers"]):
        _warned = True
        logger.warning(
            "live scores: the proxy in front does not pass WebSockets on, so pages use slower ways "
            "(docs/deploy.md, nginx)"
        )
