"""A match with a live score, and a page that follows it, for the tests of live scores."""

import asyncio
import datetime as dt
import json

from django.utils import timezone

from soccer.models import LiveState
from soccer.services import live_socket


def live(match, *, silent=dt.timedelta(), **over):
    heard = timezone.now() - silent
    values = {
        "key": "k",
        "seq": 1,
        "began_at": heard,
        "home_team_id": match.home_team_id,
        "away_team_id": match.away_team_id,
        "sent_at": heard,
        "run": "00000000-0000-4000-8000-000000000001",
        "game_stage": "first_half",
        "game_ms": 60_000,
        "remaining_ms": 540_000,
        "running": True,
        "home": 2,
        "away": 1,
        "as_of": heard,
        "last_seen": heard,
        **over,
    }
    return LiveState.objects.update_or_create(match=match, defaults=values)[0]


class Page:
    """A page on the WebSocket of ``rcj_scoreboard.asgi``."""

    def __init__(self, application, *, client="192.0.2.7"):
        self.inbox, self.sent = asyncio.Queue(), asyncio.Queue()
        scope = {"type": "websocket", "path": live_socket.PATH}
        scope |= {"client": (client, 50000), "headers": []}
        self.inbox.put_nowait({"type": "websocket.connect"})
        self.task = asyncio.create_task(application(scope, self.inbox.get, self.sent.put))

    async def message(self):
        async with asyncio.timeout(10):
            return await self.sent.get()

    async def news(self):
        """The next message that says something about a match."""
        while True:
            message = json.loads((await self.message())["text"])
            if len(message) > 1:
                return message

    async def say(self, text):
        assert (await self.message())["type"] == "websocket.accept"
        await self.inbox.put({"type": "websocket.receive", "text": text})

    async def leave(self):
        await self.inbox.put({"type": "websocket.disconnect"})
        await self.task
