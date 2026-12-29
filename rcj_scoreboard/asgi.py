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

live_socket.served = True
phones = WSGIMiddleware(django_app, workers=PHONE_THREADS)
pages = WSGIMiddleware(django_app, workers=int(os.environ.get("WEB_THREADS") or 4))


def _in_time(receive):
    """Django sees a stalled body as a broken connection (``UnreadablePostError``)."""

    async def receive_in_time():
        async with asyncio.timeout(BODY_SILENCE):
            return await receive()

    return receive_in_time


async def application(scope, receive, send):
    if scope["type"] != "websocket":
        lane = phones if scope["path"].startswith(PHONES) else pages
        await lane(scope, _in_time(receive), send)
    elif scope["path"] == live_socket.PATH:
        await live_socket.serve(receive, send)
    elif scope["path"] == phone_socket.PATH:
        await phone_socket.serve(scope, receive, send, phones)
    else:
        await receive()
        await send({"type": "websocket.close"})
