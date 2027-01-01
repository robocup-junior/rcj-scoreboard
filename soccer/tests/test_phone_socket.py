"""``match/live/``: the referee app's live events over a WebSocket of ``rcj_scoreboard.asgi``."""

import asyncio
import json

import pytest
from a2wsgi import WSGIMiddleware
from django.core.cache import cache
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from soccer.api import phone_socket
from soccer.models import LiveEvent, LiveState
from soccer.services import live_events, live_push, live_socket
from soccer.tests.factories import MatchFactory
from soccer.tests.live_page import Page
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.simulated_phone import SimulatedPhone


class PhoneSocket(Page):
    """A phone's end of the socket."""

    def __init__(self, application, *headers, scheme="ws", client="192.0.2.7"):
        self.inbox, self.sent = asyncio.Queue(), asyncio.Queue()
        scope = {
            "type": "websocket",
            "http_version": "1.1",
            "scheme": scheme,
            "path": phone_socket.PATH,
            "query_string": b"",
            "client": (client, 50000),
            "server": ("testserver", 80),
            "headers": [(b"Host", b"testserver"), *headers],
        }
        self.inbox.put_nowait({"type": "websocket.connect"})
        self.task = asyncio.create_task(application(scope, self.inbox.get, self.sent.put))

    async def accepted(self):
        assert (await self.message())["type"] == "websocket.accept"
        return self

    async def reply(self, body):
        text = body if isinstance(body, str) else json.dumps(body)
        await self.inbox.put({"type": "websocket.receive", "text": text})
        return json.loads((await self.message())["text"])

    async def refusal(self, body):
        """The error ``body`` gets; the server hangs up after it."""
        error = await self.reply(body)
        await self.closed()
        assert (error["type"], error["ok"]) == ("error", False)
        return error

    async def closed(self):
        assert (await self.message())["type"] == "websocket.close"
        await self.task


def bearer(raw):
    return b"Authorization", f"Bearer {raw}".encode()


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


@pytest.fixture
def raw(match):
    return mint_scorer_token(match)[1]


@pytest.fixture
def phone(match):
    return SimulatedPhone(match.code)


@pytest.fixture
def application(db, monkeypatch):
    cache.clear()  # the rate limits
    monkeypatch.setattr(live_socket, "served", True)  # importing the entry point sets it
    from rcj_scoreboard.asgi import application

    return application


def _statuses(ack):
    return [result["status"] for result in ack["results"]]


class TestInDjango:
    pytestmark = [
        pytest.mark.django_db(transaction=True),
        pytest.mark.skipif(
            connection.vendor != "postgresql", reason="Django's threads need the test's database"
        ),
    ]

    def test_events_count_once_on_either_way(self, application, client, phone, match, raw):
        start = phone.start()
        phone.play(63)
        batch = phone.batch(start, phone.goal("away"))

        async def scenario():
            socket = await PhoneSocket(application, bearer(raw)).accepted()
            ack = await socket.reply(batch)
            assert (ack["type"], ack["ok"]) == ("ack", True)
            assert _statuses(ack) == ["accepted", "accepted"]
            phone.play(2)
            assert _statuses(await socket.reply(phone.batch())) == []
            await socket.leave()

        asyncio.run(scenario())
        state = LiveState.objects.get(match=match)
        assert (state.home, state.away, state.game_ms) == (0, 1, 65_000)
        again = client.post(
            reverse("soccer_api:match_events"),
            data=json.dumps(batch),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        assert _statuses(again.json()) == ["duplicate", "duplicate"]
        assert LiveEvent.objects.count() == 2

    def test_refusals_have_the_reason_and_close(self, application, phone, match, raw):
        async def refusal(token, body):
            socket = await PhoneSocket(application, bearer(token)).accepted()
            return await socket.refusal(body)

        def refused(token, body):
            return asyncio.run(refusal(token, body))

        assert refused(raw[:-1], phone.batch(phone.goal()))["reason"] == "unauthorized"
        malformed = refused(raw, "{")
        assert malformed["reason"] == "invalid" and malformed["errors"]
        # Counted in bytes, as over HTTPS.
        large = json.dumps("ä" * (live_events.MAX_BODY_BYTES // 2), ensure_ascii=False)
        assert refused(raw, large)["reason"] == "too_large"
        tournament = match.stage.league.tournament
        tournament.is_archived, tournament.archived_at = True, timezone.now()
        tournament.save()
        assert refused(raw, phone.batch(phone.goal()))["reason"] == "archived"
        assert not LiveEvent.objects.exists()

    def test_a_page_shows_a_goal_from_the_socket(
        self, application, public_tournament, phone, match, raw, monkeypatch
    ):
        monkeypatch.setattr(live_socket, "hub", live_socket.Hub())
        page_pass = live_push.live_pass(public_tournament)

        async def scenario():
            page = Page(application)
            await page.say(page_pass)
            assert (await page.news())["states"] == []
            socket = await PhoneSocket(application, bearer(raw)).accepted()
            await socket.reply(phone.batch(phone.start(), phone.goal()))
            (state,) = (await page.news())["states"]
            assert (state["id"], state["home"], state["away"]) == (match.pk, 1, 0)
            await socket.leave()
            await page.leave()
            live_socket.hub._task.cancel()
            await asyncio.gather(live_socket.hub._task, return_exceptions=True)

        asyncio.run(scenario())

    @pytest.mark.parametrize("trickles", [False, True])
    def test_a_request_that_stalls_gives_its_thread_back(
        self, application, raw, monkeypatch, trickles
    ):
        monkeypatch.setattr("rcj_scoreboard.asgi.SILENCE", 0.2)
        part = {"type": "http.request", "body": b" ", "more_body": True}
        parts = [part]
        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": phone_socket.EVENTS_PATH,
            "query_string": b"",
            "client": ("192.0.2.7", 50000),
            "server": ("testserver", 80),
            "headers": [
                (b"host", b"testserver"),
                (b"content-type", b"application/json"),
                (b"content-length", b"1000"),
                bearer(raw),
            ],
        }
        sent = []

        async def receive():
            if trickles:
                await asyncio.sleep(0.05)
                return part
            return parts.pop() if parts else await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        async def scenario():
            async with asyncio.timeout(10):
                await application(scope, receive, send)

        asyncio.run(scenario())
        assert sent[0]["status"] == 500


def test_a_visitor_who_stops_reading_gives_the_thread_back(application, monkeypatch):
    def django(environ, start_response):
        start_response("200 OK", [])
        return iter([b"x"] * 50)

    monkeypatch.setattr("rcj_scoreboard.asgi.SILENCE", 0.2)
    monkeypatch.setattr("rcj_scoreboard.asgi.pages", WSGIMiddleware(django, workers=1))
    scope = {"type": "http", "http_version": "1.1", "method": "GET", "path": "/"}
    scope |= {"query_string": b"", "headers": []}
    read = []

    async def stalls(message):
        await asyncio.Event().wait()

    async def reads(message):
        read.append(message)

    async def scenario():
        async with asyncio.timeout(10):
            await application(scope, asyncio.Event().wait, stalls)
            await application(scope, asyncio.Event().wait, reads)

    asyncio.run(scenario())
    assert len(read) == 52


def answers(status, body, seen=None, headers=()):
    """A Django that gives every request the same answer."""

    async def django(scope, receive, send):
        if seen is not None:
            seen.append(scope)
        await send({"type": "http.response.start", "status": status, "headers": list(headers)})
        await send({"type": "http.response.body", "body": body})

    return served_by(django)


def served_by(django):
    async def application(scope, receive, send):
        await phone_socket.serve(scope, receive, send, django)

    return application


def test_a_phone_without_a_token_or_with_a_binary_message_is_refused():
    async def scenario():
        nobody = await PhoneSocket(answers(200, b"{}")).accepted()
        error = json.loads((await nobody.message())["text"])
        assert (error["type"], error["reason"]) == ("error", "unauthorized")
        await nobody.closed()

        socket = await PhoneSocket(answers(200, b"{}"), bearer("a.b")).accepted()
        await socket.inbox.put({"type": "websocket.receive", "bytes": b"{}"})
        error = json.loads((await socket.message())["text"])
        assert (error["type"], error["reason"]) == ("error", "invalid")
        await socket.closed()

    asyncio.run(scenario())


def test_a_limited_phone_is_told_when_to_retry():
    body = json.dumps({"ok": False, "reason": "rate_limited"}).encode()

    async def scenario():
        django = answers(429, body, headers=[(b"retry-after", b"60")])
        socket = await PhoneSocket(django, bearer("a.b")).accepted()
        error = await socket.refusal("{}")
        assert (error["reason"], error["retry_after"]) == ("rate_limited", 60)

    asyncio.run(scenario())


def test_an_error_page_only_closes_the_socket():
    async def scenario():
        socket = await PhoneSocket(answers(500, b"<h1>Server Error</h1>"), bearer("a.b")).accepted()
        await socket.inbox.put({"type": "websocket.receive", "text": "{}"})
        assert await socket.message() == phone_socket.FAILED
        await socket.task

    asyncio.run(scenario())


def test_silence_closes_and_frees_the_place(monkeypatch):
    monkeypatch.setattr(phone_socket, "SILENCE", 0.05)
    monkeypatch.setattr(phone_socket, "MAX_PHONES", 1)

    async def scenario():
        silent = await PhoneSocket(answers(200, b"{}"), bearer("a.b")).accepted()
        await PhoneSocket(answers(200, b"{}"), bearer("a.b")).closed()  # no place, not accepted
        await silent.closed()
        third = await PhoneSocket(answers(200, b"{}"), bearer("a.b")).accepted()
        await third.leave()

    asyncio.run(scenario())


def test_one_address_gets_only_some_of_the_places(monkeypatch):
    monkeypatch.setattr(phone_socket, "MAX_PHONES_PER_ADDRESS", 1)

    async def breaks(scope, receive, send):
        raise OSError("the connection to the database is gone")

    async def scenario():
        django = answers(200, b"{}")
        broken = await PhoneSocket(served_by(breaks), bearer("a.b")).accepted()
        await PhoneSocket(django, bearer("a.b")).closed()  # no place, not accepted
        elsewhere = await PhoneSocket(django, bearer("a.b"), client="192.0.2.8").accepted()
        await elsewhere.leave()
        # A phone whose connection ends in an error gives its place back too.
        await broken.inbox.put({"type": "websocket.receive", "text": "{}"})
        with pytest.raises(OSError):
            await broken.task
        again = await PhoneSocket(django, bearer("a.b")).accepted()
        await again.leave()

    asyncio.run(scenario())
    assert phone_socket._places.count == 0


def test_django_sees_no_header_that_looks_like_one_of_the_proxys(monkeypatch):
    from rcj_scoreboard import asgi

    seen = []

    async def django(scope, receive, send):
        seen.append(scope)

    monkeypatch.setattr(asgi, "pages", django)
    real = (b"x-forwarded-for", b"198.51.100.4")
    scope = {"type": "http", "path": "/", "headers": [real, (b"x_forwarded_for", b"192.0.2.1")]}

    asyncio.run(asgi.application(scope, None, None))
    assert seen[0]["headers"] == [real]


def test_django_sees_the_client_and_the_scheme_the_proxy_names():
    seen = []

    async def scenario():
        socket = await PhoneSocket(
            answers(200, b"{}", seen),
            bearer("a.b"),
            (b"X-Forwarded-For", b"198.51.100.4"),
            (b"X-Forwarded-Proto", b"wss"),  # Traefik's name for it
            (b"Cookie", b"sessionid=1"),
        ).accepted()
        await socket.reply("{}")
        await socket.leave()

    asyncio.run(scenario())
    headers = dict(seen[0]["headers"])
    assert headers[b"x-forwarded-for"] == b"198.51.100.4"
    assert headers[b"x-forwarded-proto"] == b"https"
    assert b"cookie" not in headers
