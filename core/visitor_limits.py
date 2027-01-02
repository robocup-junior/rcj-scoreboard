"""Requests per visitor are limited, so that nobody keeps the others waiting
(docs/deploy.md, "Limits per visitor").

A process has only a few threads for pages (``rcj_scoreboard.asgi``). The visitors of a venue share
one address and all come at once when a round starts, so a count per address cannot tell them from
one visitor who sends very many. What protects the others is therefore the order: addresses take
turns (``Turns``), and none gets every thread. The limits that refuse are above what
one person or a venue sends.

All of it is counted in the memory of the process, before Django sees the request: with the
database cache, a count there would be a query, made in one of the threads it is to protect.
"""

import asyncio
import atexit
import contextlib
import json
import logging
import math
import re
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import Executor, Future
from contextvars import ContextVar
from functools import partial

from django.conf import settings
from django.template.loader import render_to_string

from core.ratelimit import Places, socket_client_ip

logger = logging.getLogger(__name__)

#: Seconds that a refusal takes, or whoever asks without end would be refused without end too,
#: which keeps the process as busy.
REFUSAL = 1
#: Seconds after which an address with too many requests at once may try again.
AGAIN = 10
#: Saving is refused only at this many times the limit.
SAVING = 2
MINUTE = 60

READS = ("GET", "HEAD", "OPTIONS")

#: Never refused: these have limits of their own, or are cheap, or nobody is there to try again.
SERVICES = ("/api/", "/healthz/", "/metrics/", "/favicon.ico", "/.well-known/")
LIVE_SCORES = re.compile(r"/t/[^/]+/live\.json")  # where a page gets a new pass for them

#: Stands for the session cookie of requests to ``SERVICES``.
SERVICE = 0


class Visit:
    """Whose request a task answers, and its call in the queue of ``Turns``."""

    def __init__(self, address, session):
        self.of = address, session
        self.call = None


visit = ContextVar("visit")


class Turns(Executor):
    """``count`` threads, and who gets the next free one: the addresses in turn. Within an address,
    one of its sessions, its visitors without one (``None``) and ``SERVICE`` in turn, and the
    sessions in turn too.

    An address holds all threads but one, so that somebody else always finds a thread, and a session
    holds half of them.

    The threads look for their next request themselves. If the event loop handed each one over,
    every thread would stand idle in between.
    """

    def __init__(self, count):
        self._of_address = max(1, count - 1)
        self._of_session = max(1, count // 2)
        self._waiting = OrderedDict()  # address -> its sessions -> their calls
        self._running = {}  # thread -> (address, session)
        self._changed = threading.Condition()
        self._stopping = False
        self._threads = [
            threading.Thread(target=self._work, name=f"page-{n}", daemon=True) for n in range(count)
        ]

    def submit(self, call, /, *args, **kwargs):
        address, session = visit.get().of
        future = visit.get().call = Future()
        with self._changed:
            if not self._threads[-1].ident:
                for thread in self._threads:
                    if not thread.ident:
                        thread.start()
                atexit.register(self.shutdown)
            sessions = self._waiting.setdefault(address, OrderedDict())
            calls = sessions.setdefault(session, OrderedDict())
            calls[future] = partial(call, *args, **kwargs)
            self._changed.notify()
        future.add_done_callback(partial(self._leave, address, session))
        return future

    def _leave(self, address, session, future):
        """A cancelled call leaves the queue at once, or it would cost its address a turn."""
        if not future.cancelled():
            return
        with self._changed:
            sessions = self._waiting.get(address, {})
            calls = sessions.get(session, {})
            if not calls.pop(future, None):
                return  # a thread took it just before
            if not calls:
                del sessions[session]
            if not sessions:
                del self._waiting[address]
            if self._stopping:
                self._changed.notify_all()

    def shutdown(self, wait=True, *, cancel_futures=False):
        """What was sent before the end is still answered, as by a ``ThreadPoolExecutor``."""
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        for thread in self._threads:
            if wait and thread.ident:
                thread.join()

    def _work(self):
        me = threading.get_ident()
        while True:
            with self._changed:
                self._running.pop(me, None)
                while not (found := self._next()):
                    if self._stopping and not self._waiting:
                        self._changed.notify_all()  # those who slept while somebody still waited
                        return
                    self._changed.wait()
                future, call = self._take(*found)
                self._running[me] = found
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(call())
                except BaseException as error:
                    future.set_exception(error)
            del future, call  # or the last request stays in memory until the next one

    def _next(self):
        """Looks at few of those who wait: only one who holds a thread can be passed over."""
        for address, sessions in self._waiting.items():
            if self._may(self._of_address, address):
                for session in sessions:
                    if not session or self._may(self._of_session, address, session):
                        return address, session
        return None

    def _may(self, limit, *holder):
        return sum(who[: len(holder)] == holder for who in self._running.values()) < limit

    def _take(self, address, session):
        """The next call of ``session``, which goes to the end of the line, and so does its address."""
        sessions = self._waiting[address]
        call = sessions[session].popitem(last=False)
        if sessions[session]:
            sessions.move_to_end(session)
        else:
            del sessions[session]
        if session:
            for others in (SERVICE, None):
                if others in sessions:
                    sessions.move_to_end(others, last=False)
        if sessions:
            self._waiting.move_to_end(address)
        else:
            del self._waiting[address]
        return call


class Limited:
    """``pages``, an ``a2wsgi.WSGIMiddleware``, with these limits and ``threads`` threads."""

    def __init__(self, pages, threads):
        self.pages = pages
        pages.executor = Turns(threads)
        self.places = Places()
        self._minute, self._count = None, Counter()
        self._cookie = settings.SESSION_COOKIE_NAME.encode()
        self._services = (*SERVICES, settings.STATIC_URL)
        self._warned = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.pages(scope, receive, send)
            return
        address, path = socket_client_ip(scope), scope["path"]
        if path.startswith(self._services) or LIVE_SCORES.fullmatch(path):
            await self._answer(Visit(address, SERVICE), scope, receive, send)
            return
        saves = scope["method"] not in READS
        factor = SAVING if saves else 1
        at_once = settings.PAGES_AT_ONCE_PER_ADDRESS * factor or math.inf
        if not _is_visitors_own(scope):
            at_once = math.inf  # or the whole site might be refused
            self._warn("The proxy in front does not send the visitors' addresses: all count as one")
        if not self.places.take(address, total=math.inf, per_address=at_once):
            self._warn("An address had too many requests at once: PAGES_AT_ONCE_PER_ADDRESS")
            await _refuse(scope, receive, send, AGAIN, saves)
            return
        try:
            session = self._session(scope)
            if wait := self._wait(session, settings.PAGES_PER_MINUTE_PER_SESSION * factor):
                self._warn("A session made too many requests: PAGES_PER_MINUTE_PER_SESSION")
                await _refuse(scope, receive, send, wait, saves)
                return
            await self._answer(Visit(address, session), scope, receive, send)
        finally:
            self.places.give_back(address)

    async def _answer(self, mine, scope, receive, send):
        """A page view leaves the queue when its visitor does. Otherwise everybody who reloads a
        page that takes long would wait behind the own earlier requests, and a venue that does so
        would reach the limit. A save is carried out all the same."""
        visit.set(mine)
        looks_ahead = scope["method"] in READS and not _announces_body(scope)
        message = await receive() if looks_ahead else None
        if not message or message.get("more_body"):
            await self.pages(scope, _again(message, receive), send)
            return
        left = asyncio.create_task(_drop_when_left(mine, receive))
        try:
            await self.pages(scope, _again(message, receive), send)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():  # the server stops
                raise
        finally:
            left.cancel()

    def _session(self, scope):
        """The session cookie as a number, or ``None``. Whether it is a real one is not checked:
        a made-up one only gets a turn among those of its own address."""
        for name, value in scope["headers"]:
            if name == b"cookie":
                for part in value.split(b";"):
                    key, _, cookie = part.strip().partition(b"=")
                    if key == self._cookie and cookie:
                        return hash(cookie) or 1
        return None

    def _wait(self, session, limit):
        """Counts a request; the seconds to wait if it is over the limit. With a new made-up cookie
        each time, the numbers kept are as many as the process answers requests in a minute."""
        if session is None or not limit:
            return 0
        now = time.monotonic()
        if now // MINUTE != self._minute:
            self._minute, self._count = now // MINUTE, Counter()
        if self._count[session] >= limit:
            return math.ceil(MINUTE - now % MINUTE)
        self._count[session] += 1
        return 0

    def _warn(self, message):
        """In the log at most once a minute, and without the address: the proxy's log has it."""
        now = time.monotonic()
        if now >= self._warned.get(message, 0):
            self._warned[message] = now + MINUTE
            logger.warning("%s (docs/deploy.md, Limits per visitor)", message)


def _announces_body(scope):
    """If so, the body may take long, and whether Django reads it is up to the view."""
    return any(
        name == b"transfer-encoding" or (name == b"content-length" and value.strip() != b"0")
        for name, value in scope["headers"]
    )


def _again(message, receive):
    """``receive``, with ``message`` first if there is one."""

    async def receive_again():
        nonlocal message
        if message:
            first, message = message, None
            return first
        return await receive()

    return receive_again


async def _drop_when_left(mine, receive):
    await receive()  # the request is complete, so this is the end of the connection
    if mine.call:
        mine.call.cancel()  # does nothing once a thread has it


def _is_visitors_own(scope):
    """Whether the address is the visitor's own, as far as ``TRUSTED_PROXY_HOPS`` and the header
    tell. If not, it may be the proxy's, which all visitors share."""
    forwarded = b",".join(value for name, value in scope["headers"] if name == b"x-forwarded-for")
    entries = sum(1 for part in forwarded.split(b",") if part.strip())
    hops = settings.TRUSTED_PROXY_HOPS
    return entries >= hops if hops > 0 else not entries


async def _refuse(scope, receive, send, seconds, saves):
    """429, as a page that leads back or as JSON for a script."""
    await asyncio.sleep(REFUSAL)
    if saves:
        # A proxy that is still sending the form would not pass an earlier answer on.
        with contextlib.suppress(TimeoutError):
            while (await receive()).get("more_body"):
                pass
    accepts = b",".join(value for name, value in scope["headers"] if name == b"accept")
    if b"text/html" in accepts:
        kind = b"text/html; charset=utf-8"
        body = render_to_string("429.html", {"seconds": seconds, "saves": saves})
    else:
        kind = b"application/json"
        message = "Too many requests in a short time. "
        message += "Nothing was saved. " if saves else ""
        body = json.dumps({"ok": False, "error": f"{message}Try again in {seconds} seconds."})
    body = body.encode()
    headers = [
        (b"content-type", kind),
        (b"content-length", b"%d" % len(body)),
        (b"retry-after", b"%d" % seconds),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
    ]
    await send({"type": "http.response.start", "status": 429, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def limited(pages, threads):
    """``pages`` with these limits, unless they are switched off."""
    return Limited(pages, threads) if settings.VISITOR_LIMITS else pages
