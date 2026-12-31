"""The live scores without a WebSocket: the event stream and the answer from memory, which the
entry point gives beside Django."""

import asyncio
import json
import logging
import socket

import pytest
from django.core import signing
from uvicorn import Config

from core.ratelimit import Places, Requests
from soccer.services import live_http, live_push, live_socket

TOURNAMENT = 7
STATE = {"id": 1, "home": 2, "away": 1}


@pytest.fixture
def application(monkeypatch):
    """The entry point, with a hub that knows one match, and without Django."""
    monkeypatch.setattr(live_socket, "served", True)  # importing the entry point sets it
    from rcj_scoreboard import asgi

    async def django(scope, receive, send):
        raise AssertionError("Django was asked")

    monkeypatch.setattr(asgi, "pages", django)
    monkeypatch.setattr(live_http, "streams", Places())
    monkeypatch.setattr(live_http, "ASKS", Requests(seconds=10))
    return asgi.application


@pytest.fixture
def run(monkeypatch):
    def run(scenario):
        async def with_hub():
            hub = live_socket.Hub()
            hub.states = {TOURNAMENT: {1: STATE}}
            hub.start = lambda: None
            hub.listening.set()
            monkeypatch.setattr(live_socket, "hub", hub)
            async with asyncio.timeout(20):
                await scenario(hub)

        asyncio.run(with_hub())

    return run


def _pass():
    return signing.dumps(TOURNAMENT, salt=live_push._PASS_SALT)


class Visit:
    """A page's request to the entry point."""

    def __init__(self, application, path, key=None, *, client="192.0.2.7", headers=()):
        self.inbox, self.sent = asyncio.Queue(), asyncio.Queue()
        scope = {"type": "http", "method": "GET", "path": path, "headers": list(headers)}
        scope |= {"client": (client, 50000), "query_string": f"pass={key or _pass()}".encode()}
        self.inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})
        self.task = asyncio.create_task(application(scope, self.inbox.get, self.sent.put))

    async def start(self):
        message = await self.sent.get()
        self.headers = dict(message["headers"])
        return message["status"]

    async def body(self):
        return (await self.sent.get())["body"].decode()

    async def leave(self):
        await self.inbox.put({"type": "http.disconnect"})
        await self.task


def _news(event):
    assert event.startswith("data: ") and event.endswith("\n\n")
    return json.loads(event.removeprefix("data: "))


def test_a_stream_passes_messages_on_and_ends_with_the_server(application, run):
    async def scenario(hub):
        page = Visit(application, live_http.STREAM)
        assert await page.start() == 200
        assert page.headers[b"content-type"].startswith(b"text/event-stream")
        assert page.headers[b"x-accel-buffering"] == b"no"
        first = _news(await page.body())
        assert first["all"] and first["states"] == [STATE]
        hub._send(TOURNAMENT, live_socket._dump(gone=[1]))
        assert _news(await page.body())["gone"] == [1]

        gone = Visit(application, live_http.STREAM)
        await gone.start()
        assert live_http.streams.count == 2
        await gone.leave()
        assert live_http.streams.count == 1 and len(hub.pages[TOURNAMENT]) == 1

        hub.stop()
        assert await page.body() == ""  # a complete answer, not a broken one
        await page.task
        assert live_http.streams.count == 0 and hub.pages == {}
        late = Visit(application, live_http.STREAM)
        assert await late.start() == 503

    run(scenario)


def test_a_page_whose_pass_is_over_is_told_so(application, run, monkeypatch):
    async def scenario(hub):
        stranger = Visit(application, live_http.STREAM, "no-pass")
        assert await stranger.start() == 200  # a page cannot see another status
        assert (await stranger.body()).startswith("event: expired\n")
        stranger = Visit(application, live_http.NOW, "no-pass")
        assert await stranger.start() == 403

        monkeypatch.setattr(live_socket, "_lifetime", lambda: 0.05)
        page = Visit(application, live_http.STREAM)
        await page.start()
        await page.body()
        assert (await page.body()).startswith("event: expired\n")
        await page.task
        assert live_http.streams.count == 0

    run(scenario)


def test_one_address_cannot_take_all_streams_or_answers(application, run, monkeypatch):
    monkeypatch.setattr(live_http, "MAX_STREAMS", 3)
    monkeypatch.setattr(live_http, "MAX_STREAMS_PER_ADDRESS", 2)
    monkeypatch.setattr(live_http, "MAX_ASKS_PER_ADDRESS", 5)
    monkeypatch.setattr(live_http, "REFUSAL", 0.01)

    async def scenario(hub):
        async def status(path, client):
            visit = Visit(application, path, client=client)
            return await visit.start()

        here = [await status(live_http.STREAM, "192.0.2.7") for _ in range(3)]
        there = [await status(live_http.STREAM, "192.0.2.8") for _ in range(2)]
        assert (here, there) == ([200, 200, 503], [200, 503])
        # Who gets no stream asks. A stream counts as an answer, so that nobody opens them
        # without end either.
        assert [await status(live_http.NOW, "192.0.2.7") for _ in range(3)] == [200, 200, 429]
        assert await status(live_http.NOW, "192.0.2.8") == 200
        monkeypatch.setattr(live_http.ASKS, "_span", None)  # the next 10 seconds
        assert await status(live_http.NOW, "192.0.2.7") == 200

    run(scenario)


def test_the_answer_from_memory_is_what_a_websocket_gets_first(application, run):
    async def scenario(hub):
        page = Visit(application, live_http.NOW)
        assert await page.start() == 200
        answer = json.loads(await page.body())
        assert answer.pop("now") and answer == {"states": [STATE], "all": True}

    run(scenario)


def test_a_websocket_that_a_proxy_broke_is_answered_and_named_once(
    application, run, monkeypatch, caplog
):
    monkeypatch.setattr(live_http, "_warned", False)

    async def scenario(hub):
        for _ in range(2):
            headers = [(b"sec-websocket-key", b"x")]
            page = Visit(application, live_socket.PATH, headers=headers)
            assert await page.start() == 426

    with caplog.at_level(logging.WARNING, live_http.__name__):
        run(scenario)
    assert len(caplog.records) == 1 and "docs/deploy.md" in caplog.text


def test_a_restart_does_not_wait_for_an_open_stream(application, run):
    """Uvicorn waits for every open answer, for up to 20 s with the worker's settings."""
    from rcj_scoreboard.worker import LiveServer, Worker

    async def scenario(hub):
        listener = socket.create_server(("127.0.0.1", 0))
        options = Worker.CONFIG_KWARGS | {"log_config": None}
        server = LiveServer(Config(application, **options))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        reader, writer = await asyncio.open_connection(*listener.getsockname())
        writer.write(f"GET {live_http.STREAM}?pass={_pass()} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        await reader.readuntil(b"data: ")
        server.should_exit = True
        async with asyncio.timeout(5):
            rest = await reader.read()
            await serving
        assert rest.endswith(b"0\r\n\r\n")  # the stream ended, it was not cut off
        writer.close()

    run(scenario)
