"""A Line run to judge on the new pages, and the calls the pages make."""

import base64
import io
import json

from django.urls import reverse
from PIL import Image

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue.judge import flow
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage
from tests.helpers import give_permission

#: What a judge entered: one lack of progress on the first stretch, the exit bonus, two minutes.
LOG = {
    "v": 2,
    "start": {"checks": {"name": "ok", "team": "ok", "robot": "ok"}},
    "clock": {"seconds": 120},
    "inputs": {"in_stretches": {"cp:1": {"lop": 1}}, "in_exit": True},
    "controls": {},
    "events": [{"seq": 1, "label": "Lack of progress"}],
}


def png_url(color="black", size=(8, 8)) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def judge_url(name, stage, run) -> str:
    return reverse(
        f"rescue:stage_run_judge_{name}",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def send(client, method, name, stage, run, body=None, *, raw=None):
    """A page's call: ``body`` as JSON (or ``raw`` bytes) with the verb."""
    data = raw if raw is not None else json.dumps(body if body is not None else {})
    return getattr(client, method)(
        judge_url(name, stage, run), data=data, content_type="application/json"
    )


class JudgedRun:
    """A Line run with a map, a team, and a judge seated on it who holds the judge role."""

    def __init__(self, client, **run):
        self.tournament = TournamentFactory(is_public=False)
        self.stage = _run_stage(self.tournament)
        self.team = TeamFactory(league=self.stage.league, name="Rolling Stones")
        self.map = RescueMapFactory(stage=self.stage, definition=_map_with_two_checkpoints())
        run.setdefault("status", RescueRun.Status.PENDING)
        self.run = RescueRunFactory(stage=self.stage, map=self.map, team=self.team, **run)
        self.judge = UserFactory()
        give_permission(self.judge, self.tournament, "rescue.judge")
        RunPerson.objects.create(run=self.run, user=self.judge, role="rescue.judge")
        self.host = _member(self.tournament, TournamentMembership.Role.HOST)
        self.client = client
        client.force_login(self.judge)

    def refresh(self):
        self.run.refresh_from_db()
        return self.run

    def put(self, log):
        return send(self.client, "put", "draft", self.stage, self.run, log)

    def post(self, name, body=None):
        if name in ("sign", "no_show"):  # like the page: the newest event it knows
            events = saved(self.refresh())["events"]
            body = {"last": events[-1] if events else None, **(body or {})}
        return send(self.client, "post", name, self.stage, self.run, body)

    def advance(self):
        return self.post("advance", {"generation": saved(self.refresh()).get("generation", 0)})

    def seen(self) -> dict:
        """The score and time the captain's screen shows for the stored draft, as Sign sends them."""
        shown = self.post("preview", {"log": saved(self.refresh())}).json()
        return {"score": shown.get("score"), "time_seconds": shown.get("time_seconds")}

    def sign_both(self, **captain):
        self.post("sign", {"role": "judge", "name": "Jo Judge", "image": png_url()})
        body = {"role": "captain", "name": "Cap Tain", "agrees": True, **self.seen(), **captain}
        return self.post("sign", body)

    def started(self, log=None):
        """Advanced, with ``log`` (default :data:`LOG`) saved as the draft."""
        assert self.advance().status_code == 200
        assert self.put(log or LOG).status_code == 200


def saved(run) -> dict:
    return flow.current(run)
