"""The production server's entry point: Django as before, and the live scores, which stay open or are
asked for every few seconds and therefore never reach Django.

Django stays a WSGI app on a fixed number of threads (per process ``WEB_THREADS``, and
``PHONE_THREADS`` for the referee app), so the number of database connections
stays fixed too, however many pages are open.
"""

import asyncio
import os

from a2wsgi import WSGIMiddleware

from core.visitor_limits import limited
from rcj_scoreboard.wsgi import application as django_app
from soccer.api import phone_socket
from soccer.services import live_http, live_socket

#: Requests from the referees' phones and from game controllers never wait behind page views.
PHONES = ("/api/v1/soccer/", "/api/v1/live/")
PHONE_THREADS = 2

#: Seconds a request may stall while its body arrives, or its answer leaves. A phone that leaves
#: the Wi-Fi meanwhile never closes the connection, and Gunicorn's timeout does not end the thread
#: that waits.
SILENCE = 60
#: Bytes a second that either needs beyond its first ``SILENCE`` seconds, so that one byte now and
#: then does not hold a thread either.
MIN_RATE = 10_000

live_socket.served = True
phones = WSGIMiddleware(django_app, workers=PHONE_THREADS)
page_threads = int(os.environ.get("WEB_THREADS") or 4)
pages = limited(WSGIMiddleware(django_app, workers=page_threads), page_threads)


def _in_time(receive):
    """Django sees a body that stalls or trickles in as a broken connection
    (``UnreadablePostError``)."""
    clock = asyncio.get_running_loop().time
    deadline = None
    complete = False

    async def receive_in_time():
        nonlocal deadline, complete
        if complete:  # only the end of the connection is left to wait for
            return await receive()
        now = clock()
        deadline = deadline or now + SILENCE
        async with asyncio.timeout_at(min(deadline, now + SILENCE)):
            message = await receive()
        deadline += len(message.get("body", b"")) / MIN_RATE
        complete = not message.get("more_body")
        return message

    return receive_in_time


def _sent_in_time(send):
    """A visitor who takes an answer too slowly gets no more of it. The rest is dropped, so that
    Django comes to its end; the server then closes the connection."""
    clock = asyncio.get_running_loop().time
    left = SILENCE

    async def send_in_time(message):
        nonlocal left
        if left <= 0:
            return
        began = clock()
        try:
            async with asyncio.timeout(left):
                await send(message)
        except TimeoutError:
            left = 0
            return
        earned = len(message.get("body", b"")) / MIN_RATE
        left = min(SILENCE, left - (clock() - began) + earned)

    return send_in_time


def _headers(scope):
    """Without names that hold an underscore, as Gunicorn's own workers do: WSGI cannot tell
    ``X_Forwarded_For`` from the ``X-Forwarded-For`` of the proxy, which the rate limits trust."""
    return [(name, value) for name, value in scope["headers"] if b"_" not in name]


async def application(scope, receive, send):
    if scope["type"] == "http" and scope["path"] in live_http.PATHS:
        await live_http.serve(scope, receive, send)
    elif scope["type"] != "websocket":
        lane = phones if scope["path"].startswith(PHONES) else pages
        await lane({**scope, "headers": _headers(scope)}, _in_time(receive), _sent_in_time(send))
    elif scope["path"] == live_socket.PATH:
        await live_socket.serve(scope, receive, send)
    elif scope["path"] == phone_socket.PATH:
        await phone_socket.serve(scope, receive, send, phones)
    else:
        await receive()
        await send({"type": "websocket.close"})
