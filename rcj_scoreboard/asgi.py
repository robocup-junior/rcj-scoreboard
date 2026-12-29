"""The production server's entry point: Django as before, and the live scores' WebSockets.

Django stays a WSGI app on a fixed number of threads (per process ``WEB_THREADS``, and
``PHONE_THREADS`` for the referee app), so the number of database connections
stays fixed too, however many pages are open.
"""

import asyncio
import os

from a2wsgi import WSGIMiddleware

from rcj_scoreboard.wsgi import application as django_app
from soccer.api import phone_socket
from soccer.services import live_socket

#: Requests from the referees' phones and from game controllers never wait behind page views.
PHONES = ("/api/v1/soccer/", "/api/v1/live/")
PHONE_THREADS = 2

#: Seconds a request may stall while its body arrives. A phone that leaves the Wi-Fi meanwhile
#: never closes the connection, and Gunicorn's timeout does not end the thread that waits.
BODY_SILENCE = 60
#: Bytes a second that a body needs beyond its first ``BODY_SILENCE`` seconds, so that one byte
#: now and then does not hold a thread either.
BODY_RATE = 10_000

live_socket.served = True
phones = WSGIMiddleware(django_app, workers=PHONE_THREADS)
pages = WSGIMiddleware(django_app, workers=int(os.environ.get("WEB_THREADS") or 4))


def _in_time(receive):
    """Django sees a body that stalls or trickles in as a broken connection
    (``UnreadablePostError``)."""
    clock = asyncio.get_running_loop().time
    deadline = None

    async def receive_in_time():
        nonlocal deadline
        now = clock()
        deadline = deadline or now + BODY_SILENCE
        async with asyncio.timeout_at(min(deadline, now + BODY_SILENCE)):
            message = await receive()
        deadline += len(message.get("body", b"")) / BODY_RATE
        return message

    return receive_in_time


def _headers(scope):
    """Without names that hold an underscore, as Gunicorn's own workers do: WSGI cannot tell
    ``X_Forwarded_For`` from the ``X-Forwarded-For`` of the proxy, which the rate limits trust."""
    return [(name, value) for name, value in scope["headers"] if b"_" not in name]


async def application(scope, receive, send):
    if scope["type"] != "websocket":
        lane = phones if scope["path"].startswith(PHONES) else pages
        await lane({**scope, "headers": _headers(scope)}, _in_time(receive), send)
    elif scope["path"] == live_socket.PATH:
        await live_socket.serve(receive, send)
    elif scope["path"] == phone_socket.PATH:
        await phone_socket.serve(scope, receive, send, phones)
    else:
        await receive()
        await send({"type": "websocket.close"})
