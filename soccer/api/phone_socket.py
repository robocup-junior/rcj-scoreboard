"""The WebSocket the referee app sends its live events on.

Each message goes to Django as one ``POST match/events/``, so sign-in, limits, locks and the
audit log are those of the HTTPS way.
"""

from __future__ import annotations

import asyncio
import json

from core.ratelimit import Places, socket_client_ip

PATH = "/api/v1/soccer/match/live/"
EVENTS_PATH = "/api/v1/soccer/match/events/"
#: More phones than this per process use HTTPS.
MAX_PHONES = 200
#: And more than this from one address, which could otherwise take every place. The phones of a
#: venue share one address.
MAX_PHONES_PER_ADDRESS = 50
#: Seconds without a message until the socket is closed; the app sends one every 2 s.
SILENCE = 30

#: What Django needs of the handshake: the link's token, and whom and what the proxy forwards.
_HEADERS = {b"host", b"authorization", b"x-forwarded-for", b"x-forwarded-proto"}
#: Traefik forwards a socket's scheme as ``wss``, which Django would redirect to HTTPS.
_HTTP_SCHEMES = {b"wss": b"https", b"ws": b"http"}

CLOSE = {"type": "websocket.close"}
#: Django gave no answer of the format (an error page); the app goes on over HTTPS.
FAILED = {"type": "websocket.close", "code": 1011}

_places = Places()


async def serve(scope, receive, send, django):
    """One phone. ``django`` is the ASGI application that answers its messages."""
    await receive()  # websocket.connect
    address = socket_client_ip(scope)
    if not _places.take(address, total=MAX_PHONES, per_address=MAX_PHONES_PER_ADDRESS):
        await send(CLOSE)
        return
    try:
        await _serve(scope, receive, send, django)
    finally:
        _places.give_back(address)


async def _serve(scope, receive, send, django):
    await send({"type": "websocket.accept"})
    request = _request(scope)
    if not any(name == b"authorization" for name, _ in request["headers"]):
        await _refuse(send, {"ok": False, "reason": "unauthorized"})
        return
    while True:
        try:
            async with asyncio.timeout(SILENCE):
                message = await receive()
        except TimeoutError:
            await send(CLOSE)
            return
        if message["type"] == "websocket.disconnect":
            return
        text = message.get("text")
        if text is None:
            errors = {"__all__": ["must be a text message"]}
            await _refuse(send, {"ok": False, "reason": "invalid", "errors": errors})
            return
        status, headers, body = await _post(django, request, text.encode())
        if status == 200:
            await send({"type": "websocket.send", "text": body.decode()})
            continue
        try:
            error = json.loads(body)
        except ValueError:
            await send(FAILED)
            return
        if b"retry-after" in headers:
            error["retry_after"] = int(headers[b"retry-after"])
        await _refuse(send, error)
        return


async def _refuse(send, error):
    await send({"type": "websocket.send", "text": json.dumps({"type": "error", **error})})
    await send(CLOSE)


def _request(scope):
    """The handshake as the request every message is sent with."""
    headers = [(b"content-type", b"application/json")]
    for name, value in scope["headers"]:
        name = name.lower()
        if name == b"x-forwarded-proto":
            value = _HTTP_SCHEMES.get(value, value)
        if name in _HEADERS:
            headers.append((name, value))
    return {
        **scope,
        "type": "http",
        "method": "POST",
        "scheme": "https" if scope["scheme"] == "wss" else "http",
        "path": EVENTS_PATH,
        "raw_path": EVENTS_PATH.encode(),
        "query_string": b"",
        "headers": headers,
    }


async def _post(django, request, body):
    """``(status, headers, body)`` of Django's answer."""
    length = (b"content-length", str(len(body)).encode())
    start, chunks = {}, []

    async def receive():
        return {"type": "http.request", "body": body}

    async def send(message):
        if message["type"] == "http.response.start":
            start.update(message)
        else:
            chunks.append(message["body"])

    await django({**request, "headers": [*request["headers"], length]}, receive, send)
    return start["status"], dict(start["headers"]), b"".join(chunks)
