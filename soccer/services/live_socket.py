"""The WebSocket public pages follow live scores on, and what each web process keeps for it.

One database connection per process listens for changes (``soccer.services.live_push``). The
process keeps the current states, so a page that connects costs no database query.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time

import psycopg
from django.db import Error, connection

from core.ratelimit import Places, socket_client_ip
from soccer.services import live_push

logger = logging.getLogger(__name__)

PATH = "/live/"
#: Whether this process serves ``PATH`` and the ways of ``soccer.services.live_http``; set by
#: ``rcj_scoreboard.asgi``. Under any other server (runserver, the tests) pages ask Django instead.
served = False
#: More pages than this per process get the scores without a WebSocket.
MAX_PAGES = 5000
#: And more than this from one address, which could otherwise take every place. The visitors
#: of a venue share one address.
MAX_PAGES_PER_ADDRESS = 1000
#: A page that far behind is disconnected; it reconnects and gets the current states.
MAX_WAITING = 32
#: Seconds between the messages that name the matches heard from since the last one.
TICK = 1.0
#: A tick with nothing to name is sent only this often, to show that the feed is alive.
QUIET_TICKS = 2
#: A reading this close to what the pages already count forward to is not sent as a change.
_DRIFT_MS = 50

GONE = {"type": "websocket.close", "code": 1012}
#: The page asks ``soccer.views.live`` for a new pass, which checks its access.
PASS_EXPIRED = {"type": "websocket.close", "code": 4401}

#: How a page's connection ended: the page left, it has to come again, it needs a new pass.
LEFT, DROPPED, EXPIRED = "left", "dropped", "expired"


def pass_for(tournament) -> str:
    """What a page shows to get the scores; empty where only Django serves them."""
    return live_push.live_pass(tournament) if served else ""


def _lifetime() -> float:
    """Seconds until a page needs a new pass; spread, as a restart connects all pages at once."""
    return live_push.PASS_MAX_AGE.total_seconds() * random.uniform(0.5, 1)


def _now_ms():
    return int(time.time() * 1000)


def _dump(**message):
    return json.dumps({"now": _now_ms(), **message}, separators=(",", ":"))


def _same_reading(old, new) -> bool:
    """Whether a page that counts ``old`` forward already shows ``new``."""
    for name in ("home", "away", "teams", "stage", "running", "down", "final"):
        if old[name] != new[name]:
            return False
    if old["stage"] == "half_time":
        return True  # the pages show no clock
    passed = new["as_of"] - old["as_of"] if old["running"] else 0
    # A page that counts down shows only the time left.
    if not new["down"] and abs(old["ms"] + passed - new["ms"]) >= _DRIFT_MS:
        return False
    if old["left"] is None or new["left"] is None:  # a controller may not send the time left
        return old["left"] is new["left"]
    return abs(max(old["left"] - passed, 0) - new["left"]) < _DRIFT_MS


class Hub:
    """The live states of this process and the pages connected to it."""

    def __init__(self):
        self.states: dict[int, dict[int, dict]] = {}
        self.pages: dict[int, set[asyncio.Queue]] = {}
        self.heard: dict[int, set[int]] = {}
        self.places = Places()
        self.listening = asyncio.Event()
        self.stopping = False
        self._task = None

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def ready(self) -> bool:
        """Whether the states are current. A page that comes just after the start waits."""
        if connection.vendor != "postgresql":
            return False
        self.start()
        try:
            async with asyncio.timeout(10):
                await self.listening.wait()
        except TimeoutError:
            return False
        return not self.stopping

    def stop(self):
        """The server ends: so does every page's connection, or it would wait for them."""
        self.stopping = True
        self._drop_all()

    # --- Pages

    def current(self, tournament) -> str:
        return _dump(states=list(self.states.get(tournament, {}).values()), all=True)

    def join(self, tournament) -> asyncio.Queue:
        queue = asyncio.Queue(MAX_WAITING)
        queue.put_nowait(self.current(tournament))
        self.pages.setdefault(tournament, set()).add(queue)
        return queue

    def leave(self, tournament, queue):
        pages = self.pages.get(tournament, set())
        pages.discard(queue)
        if not pages:
            self.pages.pop(tournament, None)

    def _send(self, tournament, text):
        for queue in list(self.pages.get(tournament, ())):
            try:
                queue.put_nowait(text)
            except asyncio.QueueFull:
                self._drop(tournament, queue)

    def _drop(self, tournament, queue):
        self.leave(tournament, queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def _drop_all(self):
        for tournament, queues in list(self.pages.items()):
            for queue in list(queues):
                self._drop(tournament, queue)

    # --- The database

    async def _run(self):
        while True:
            try:
                await self._listen()
            except psycopg.Error, Error, OSError, TimeoutError:
                logger.exception("live scores: the listening connection failed")
            self.listening.clear()
            # Pages must not look alive while nothing can reach them.
            self._drop_all()
            await asyncio.sleep(2)

    async def _listen(self):
        params = connection.get_connection_params()
        del params["cursor_factory"]  # Django's cannot be used with asyncio
        params.update(application_name="live scores", autocommit=True, connect_timeout=5)
        async with await psycopg.AsyncConnection.connect(**params) as listener:
            # Listen first: a change during the load arrives after it and wins.
            await listener.execute(f"LISTEN {live_push.CHANNEL}")
            self.states = await asyncio.to_thread(_load_states)
            self.heard = {}
            self.listening.set()
            ticks = asyncio.create_task(self._tick())
            try:
                while True:
                    async for note in listener.notifies(timeout=5):
                        self._take(json.loads(note.payload))
                    async with asyncio.timeout(5):
                        await listener.execute("SELECT 1")
            finally:
                ticks.cancel()

    def _take(self, message):
        tournament, match, state = message["tournament"], message["id"], message["state"]
        states = self.states.setdefault(tournament, {})
        old = states.get(match)
        if state is None:
            if states.pop(match, None):
                self._send(tournament, _dump(gone=[match]))
            return
        if old and _same_reading(old, state):
            if state["seen"] > old["seen"]:
                old["seen"] = state["seen"]
                self.heard.setdefault(tournament, set()).add(match)
            return
        states[match] = state
        self._send(tournament, _dump(states=[state]))

    def _forget_silent(self):
        """Drop the matches a fresh load would leave out too."""
        oldest = _now_ms() - live_push.FOLLOWED_FOR.total_seconds() * 1000
        for tournament, states in self.states.items():
            silent = [match for match, state in states.items() if state["seen"] <= oldest]
            if silent:
                for match in silent:
                    del states[match]
                self._send(tournament, _dump(gone=silent))

    async def _tick(self):
        count = 0
        while True:
            await asyncio.sleep(TICK)
            count += 1
            self._forget_silent()
            heard, self.heard = self.heard, {}
            quiet = _dump() if count % QUIET_TICKS == 0 else None
            for tournament in list(self.pages):
                if matches := heard.get(tournament):
                    self._send(tournament, _dump(heard=sorted(matches)))
                elif quiet:
                    self._send(tournament, quiet)


def _load_states():
    try:
        return live_push.all_states()
    finally:
        connection.close()


hub = Hub()


async def follow(tournament, receive, write) -> str:
    """Give ``write`` every message for a page until it ends, and say why it did: ``LEFT``,
    ``DROPPED`` or ``EXPIRED``."""
    queue = hub.join(tournament)
    reader = asyncio.create_task(_until_closed(receive))
    writer = asyncio.create_task(_write(queue, write))
    try:
        over, _ = await asyncio.wait(
            {reader, writer}, timeout=_lifetime(), return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        hub.leave(tournament, queue)
        reader.cancel()
        writer.cancel()
        await asyncio.gather(reader, writer, return_exceptions=True)
    if not over:
        return EXPIRED
    return LEFT if reader in over or writer.exception() else DROPPED


async def _until_closed(receive):
    while not (await receive())["type"].endswith(".disconnect"):
        pass


async def _write(queue, write):
    while (text := await queue.get()) is not None:
        await write(text)


async def serve(scope, receive, send):
    """One page: it sends the pass from its HTML, then only listens."""
    await receive()  # websocket.connect
    address = socket_client_ip(scope)
    if not hub.places.take(address, total=MAX_PAGES, per_address=MAX_PAGES_PER_ADDRESS):
        await send({"type": "websocket.close"})
        return
    try:
        await _serve(receive, send)
    finally:
        hub.places.give_back(address)


async def _serve(receive, send):
    await send({"type": "websocket.accept"})
    try:
        async with asyncio.timeout(10):
            first = await receive()
    except TimeoutError:
        await send(GONE)  # a slow network: the page tries again
        return
    if first["type"] == "websocket.disconnect":
        return
    tournament = live_push.tournament_of_pass(first.get("text") or "")
    if tournament is None:
        await send(PASS_EXPIRED)
        return
    if not await hub.ready():
        await send(GONE)
        return

    async def write(text):
        await send({"type": "websocket.send", "text": text})

    end = await follow(tournament, receive, write)
    if end != LEFT:
        await send(PASS_EXPIRED if end == EXPIRED else GONE)
