"""``core.visitor_limits``: whose request gets the next thread, and which ones are refused."""

import asyncio
import json
import logging
import threading
import time

import pytest
from a2wsgi import WSGIMiddleware

from core import visitor_limits
from core.visitor_limits import Turns, Visit, limited, visit


@pytest.fixture(autouse=True)
def quick(settings, monkeypatch):
    settings.TRUSTED_PROXY_HOPS = 1
    monkeypatch.setattr(visitor_limits, "REFUSAL", 0)


class Site:
    """Django behind the limits; a request runs until it is finished."""

    def __init__(self):
        self.running, self.tasks, self.visitors = {}, {}, []
        self.app = limited(self, 4)

    async def __call__(self, scope, receive, send):
        name = scope["name"]
        self.visitors.append(visit.get().of)
        self.running[name] = asyncio.Event()
        try:
            await self.running[name].wait()
        finally:
            del self.running[name]
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def ask(self, name, *, address="A", session="", path="/", method="GET", accept="*/*"):
        """Send a request, and wait until it runs or is answered."""
        headers = [(b"accept", accept.encode())]
        if address:
            headers.append((b"x-forwarded-for", address.encode()))
        if session:
            headers.append((b"cookie", f"csrftoken=1; sessionid={session}".encode()))
        scope = {"type": "http", "method": method, "path": path, "headers": headers}
        sent = []
        messages = [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive():
            return messages.pop() if messages else await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        async def answer():
            await self.app(scope | {"name": name, "client": ("10.0.0.1", 1)}, receive, send)
            return sent

        self.tasks[name] = asyncio.create_task(answer())
        await settle()

    async def finish(self, name):
        self.running[name].set()
        await settle()

    async def status(self, name, **request):
        """The status of a request that nothing keeps waiting."""
        await self.ask(name, **request)
        if name in self.running:
            await self.finish(name)
        return (await self.tasks[name])[0]["status"]


async def settle():
    for _ in range(9):
        await asyncio.sleep(0)


class Pool:
    """``Turns`` with calls that run until they are finished."""

    def __init__(self, threads):
        self.turns = Turns(threads)
        self.begun, self.ends, self.answers = [], {}, {}

    def ask(self, name, address="A", session=None):
        self.ends[name] = threading.Event()
        visit.set(Visit(address, session))
        self.answers[name] = self.turns.submit(self._run, name)

    def _run(self, name):
        self.begun.append(name)
        assert self.ends[name].wait(10)
        if name == "broken":
            raise RuntimeError

    def finish(self, *names):
        for name in names:
            self.ends[name].set()

    def begins(self, count):
        """Whether ``count`` calls have begun by now, and no further one does."""
        until = time.monotonic() + 5
        while len(self.begun) < count and time.monotonic() < until:
            time.sleep(0.002)
        time.sleep(0.03)
        return len(self.begun) == count

    def close(self):
        self.finish(*self.ends)
        self.turns.shutdown()


@pytest.fixture
def pool():
    pools = []

    def make(threads):
        pools.append(Pool(threads))
        return pools[-1]

    yield make
    for each in pools:
        each.close()


def test_an_address_leaves_a_thread_to_the_others(pool):
    site = pool(4)
    for n in range(9):
        site.ask(f"a{n}", session=n if n % 2 else None)
    assert site.begins(3)
    site.ask("b", "B")
    assert site.begins(4)  # at once, though A asked first
    assert site.begun[-1] == "b"
    site.finish("b")
    assert site.begins(4)
    site.finish("a0")
    assert site.begins(5)


def test_the_visitors_of_one_address_take_turns(pool):
    site = pool(2)  # one for each address
    site.ask("first")
    assert site.begins(1)
    for n in range(3):
        site.ask(f"none{n}")
    for n in range(3):
        site.ask(f"x{n}", session=1)
    site.ask("y", session=2)
    site.ask("live", session=visitor_limits.SERVICE)
    site.finish(*site.ends)
    assert site.begins(9)
    assert site.begun == ["first", "none0", "x0", "none1", "live", "y", "none2", "x1", "x2"]


def test_one_session_does_not_take_all_that_its_address_may_have(pool):
    site = pool(4)
    site.ask("x0", session=1)
    site.ask("x1", session=1)
    site.ask("x2", session=1)
    site.ask("y", session=2)
    assert site.begins(3)
    assert set(site.begun) == {"x0", "x1", "y"}


def test_a_request_that_fails_or_is_given_up_leaves_the_thread_to_the_next(pool):
    site = pool(1)
    for name in ("broken", "gone", "next"):
        site.ask(name)
    assert site.begins(1)
    site.answers["gone"].cancel()
    site.finish("broken")
    assert site.begins(2)
    assert isinstance(site.answers["broken"].exception(), RuntimeError)
    assert site.begun == ["broken", "next"]


def test_requests_that_are_given_up_cost_their_address_no_turn(pool):
    site = pool(1)
    site.ask("first", "C")
    assert site.begins(1)
    for n in range(3):
        site.ask(f"gone{n}", "A")
        site.ask(f"a{n}", "A")
        site.ask(f"b{n}", "B")
    site.ask("gone", "D")
    for name in ("gone0", "gone1", "gone2", "gone"):
        site.answers[name].cancel()
    assert set(site.turns._waiting) == {"A", "B"}
    site.finish(*site.ends)
    assert site.begins(7)
    assert site.begun == ["first", "a0", "b0", "a1", "b1", "a2", "b2"]
    assert not site.turns._waiting


def test_the_end_answers_everybody_who_still_waits(pool):
    site = pool(4)
    for n in range(5):  # the fourth thread is idle, as one address may not have it
        site.ask(n)
    assert site.begins(3)
    end = threading.Thread(target=site.turns.shutdown, daemon=True)
    end.start()
    assert site.begins(3)
    site.finish(*range(5))
    end.join(5)
    assert not end.is_alive()
    assert all(answer.done() for answer in site.answers.values())


def test_a_session_has_a_limit_a_minute_and_saving_twice_that(settings, monkeypatch):
    settings.PAGES_PER_MINUTE_PER_SESSION = 2
    now = [1000.0]
    monkeypatch.setattr(visitor_limits.time, "monotonic", lambda: now[0])

    async def scenario():
        site = Site()
        assert [await site.status(n, session="x") for n in range(3)] == [200, 200, 429]
        saves = [await site.status(n, session="x", method="POST") for n in range(3)]
        assert saves == [200, 200, 429]
        for other in (
            {"session": "y"},
            {},
            {"session": "x", "path": "/api/v1/soccer/match/"},
            {"session": "x", "path": "/healthz/"},
            {"session": "x", "path": "/static/js/rcj.js"},
            {"session": "x", "path": "/t/open/live.json"},
        ):
            assert await site.status("other", **other) == 200, other
        now[0] += 60
        assert await site.status("later", session="x") == 200

    asyncio.run(scenario())


def test_an_address_has_a_limit_at_once_whatever_its_cookies(settings, caplog):
    settings.PAGES_AT_ONCE_PER_ADDRESS = 3

    async def scenario():
        site = Site()
        for n in range(3):
            await site.ask(n, session=f"made-up-{n}")
        assert await site.status("more", session="made-up-4") == 429
        assert await site.status("elsewhere", address="B") == 200
        await site.ask("static", path="/static/js/rcj.js")
        await site.ask("save", method="POST")
        assert {"static", "save"} <= set(site.running)

        sites = [site]  # a task that nobody holds any more says so in the log
        # A proxy that does not send the addresses: as one address, everybody would be refused.
        for hops, address in ((1, ""), (2, "A"), (0, "A")):
            settings.TRUSTED_PROXY_HOPS = hops
            unknown = Site()
            sites.append(unknown)
            for n in range(9):
                await unknown.ask(n, address=address)
            assert len(unknown.running) == 9, (hops, address)
            assert {each[0] for each in unknown.visitors} == {"10.0.0.1"}  # one turn for all

    with caplog.at_level(logging.WARNING, logger="core.visitor_limits"):
        asyncio.run(scenario())
    warnings = [record for record in caplog.records if record.name == "core.visitor_limits"]
    assert [record.args[0].partition(":")[0] for record in warnings] == [
        "An address had too many requests at once",
        *["The proxy in front does not send the visitors' addresses"] * 3,
    ]


@pytest.mark.parametrize(
    ("method", "accept", "says"),
    [
        ("GET", "text/html,*/*", '<meta http-equiv="refresh" content="10">'),
        ("POST", "text/html,*/*", "then send the form again from this page"),
        ("POST", "application/json", "Nothing was saved. Try again in 10 seconds."),
    ],
)
def test_a_refusal_says_when_to_try_again_and_what_became_of_a_save(settings, method, accept, says):
    settings.PAGES_AT_ONCE_PER_ADDRESS = 1

    async def scenario():
        site = Site()
        for n in range(2):
            await site.ask(n)
            await site.ask(f"save{n}", method="POST")
        await site.ask("over", method=method, accept=accept)
        start, body = await site.tasks["over"]
        assert (start["status"], dict(start["headers"])[b"retry-after"]) == (429, b"10")
        text = body["body"].decode()
        assert says in (text if "html" in accept else json.loads(text)["error"])
        assert ("refresh" in text) == (method == "GET")

    asyncio.run(scenario())


def test_a_page_view_leaves_the_queue_with_its_visitor_but_a_save_does_not():
    held, begun, went = threading.Event(), [], {}

    def django(environ, start_response):
        begun.append(environ["PATH_INFO"])
        assert held.wait(10)
        start_response("200 OK", [])
        return [b"page"]

    async def scenario():
        app = limited(WSGIMiddleware(django), 1)
        sent = {}

        def ask(name, method="GET"):
            messages = [{"type": "http.request", "body": b"", "more_body": False}]
            went[name] = asyncio.Event()

            async def receive():
                if messages:
                    return messages.pop()
                await went[name].wait()
                return {"type": "http.disconnect"}

            async def send(message):
                sent.setdefault(name, []).append(message)

            scope = {"type": "http", "http_version": "1.1", "method": method, "path": f"/{name}"}
            scope |= {"query_string": b"", "headers": [(b"x-forwarded-for", b"A")]}
            return asyncio.create_task(app(scope, receive, send))

        async with asyncio.timeout(10):
            first, gone, stays = ask("first"), ask("gone"), ask("stays")
            save = ask("save", "POST")
            while not begun:
                await asyncio.sleep(0.005)
            await settle()
            for name in ("first", "gone", "save"):
                went[name].set()
            await gone
            for n in range(20):  # open, send, close, again and again
                again = ask(f"again{n}")
                await settle()
                went[f"again{n}"].set()
                await again
            assert app.places.count == 3
            queues = app.pages.executor._waiting["A"].values()
            assert sum(len(calls) for calls in queues) == 2  # "stays" and "save"
            held.set()
            await asyncio.gather(first, stays, save)
        assert begun == ["/first", "/stays", "/save"]
        assert set(sent) == {"first", "stays", "save"}
        assert app.places.count == 0
        app.pages.executor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("header", [(b"content-length", b"5"), (b"transfer-encoding", b"chunked")])
def test_a_page_view_does_not_wait_for_a_body_that_never_comes(header):
    async def pages(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def scenario():
        sent = []
        headers = [(b"x-forwarded-for", b"A"), header]
        scope = {"type": "http", "method": "GET", "path": "/", "headers": headers}

        async def send(message):
            sent.append(message)

        class App:
            __call__ = staticmethod(pages)

        async with asyncio.timeout(1):
            await limited(App(), 1)(scope, asyncio.Event().wait, send)
        assert sent[0]["status"] == 200

    asyncio.run(scenario())


def test_the_limits_can_be_switched_off(settings):
    settings.PAGES_PER_MINUTE_PER_SESSION = settings.PAGES_AT_ONCE_PER_ADDRESS = 0

    async def scenario():
        site = Site()
        for n in range(5):
            await site.ask(n, session="x")
        assert len(site.running) == 5

    asyncio.run(scenario())
    settings.VISITOR_LIMITS = False
    django = object()
    assert limited(django, 4) is django
