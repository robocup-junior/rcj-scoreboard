"""A referee's phone as the live event format sees it: it plays a match and signs its events."""

import base64
import datetime as dt
import json
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.utils import timezone


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class SimulatedPhone:
    HALF_MS = 600_000

    def __init__(self, match_code):
        self._private = Ed25519PrivateKey.generate()
        self.key = b64(self._private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
        self.match_code = match_code
        self.new_run()

    def new_run(self):
        self.run, self.seq = str(uuid.uuid4()), 0
        self.state = {
            "stage": "first_half",
            "game_ms": 0,
            "remaining_ms": self.HALF_MS,
            "running": False,
            "home": 0,
            "away": 0,
        }

    def sign(self, payload):
        text = json.dumps(payload)
        return {"payload": text, "sig": b64(self._private.sign(text.encode()))}

    def payload(self, type, data=None, **over):
        self.seq += 1
        return {
            "v": 1,
            "id": str(uuid.uuid4()),
            "key": self.key,
            "match_code": self.match_code,
            "run": self.run,
            "seq": self.seq,
            "type": type,
            "at": timezone.now().isoformat(),
            **self.state,
            "user_id": None,
            "data": data or {},
            **over,
        }

    def event(self, type, data=None, **over):
        return self.sign(self.payload(type, data, **over))

    def start(self, **over):
        self.state["running"] = True
        return self.event("clock_start", **over)

    def goal(self, side="home", **over):
        self.state[side] += 1
        return self.event("goal", {"side": side, "automatic": False}, **over)

    def play(self, seconds):
        self.state["game_ms"] += seconds * 1000
        self.state["remaining_ms"] -= seconds * 1000

    def batch(self, *events, late=dt.timedelta(), **over):
        return {
            "type": "events",
            "key": self.key,
            "sent_at": (timezone.now() - late).isoformat(),
            "clock": {"run": self.run, **self.state},
            "events": list(events),
            **over,
        }
