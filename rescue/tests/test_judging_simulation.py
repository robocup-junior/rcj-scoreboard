"""View-layer tests for the Rescue Simulation judge scoring page
(rescue/judge/simulation.py). These tests only exercise the view's HTTP contract.
"""

import pytest
from django.contrib.messages import get_messages

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.rules.service import rule_set_for
from rescue.tests.judging_simulation_helpers import _judge_url
from rescue.tests.views_helpers import (
    _member,
    _simulation_run,
    _simulation_stage,
    _staff,
)
from tests.helpers import run_node
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a stage, built once for the module."""
    tournament = TournamentFactory(is_public=False)
    return tournament, _simulation_stage(tournament)


world = module_world(build_world)


@pytest.mark.sweep
def test_the_judge_page_gets_the_score_and_time_limits_of_the_rule_set(client, world):
    tournament, stage = world
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    rules = rule_set_for(stage)
    for node in rules.definition["nodes"]:
        if node.get("binds") == "sim.score":
            node["settings"].update(min=-7, max=111)
        if node.get("binds") == "sim.time":
            node["settings"]["limit"] = 333
    rules.save()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    ctx = client.get(_judge_url(tournament, stage.league, stage, run)).context
    assert (ctx["min_score"], ctx["max_score"], ctx["max_time_seconds"]) == (-7, 111, 333)


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("data", "field", "stored"),
    [
        ({"score": -1500, "minutes": 3, "seconds": 0}, "score", -1000),
        ({"score": 50, "minutes": 70, "seconds": 0}, "time_seconds", 600),  # a "70" typo
    ],
    ids=["score", "time"],
)
def test_judge_simulation_post_clamps_score_and_time(client, world, data, field, stored):
    tournament, stage = world
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _judge_url(tournament, stage.league, stage, run),
        data,
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert getattr(run, field) == stored


@pytest.mark.parametrize("locked_status", [RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW])
def test_judge_simulation_post_refused_when_run_was_locked_after_page_load(
    client, world, locked_status
):
    tournament, stage = world
    run = _simulation_run(stage, status=RescueRun.Status.RUNNING)
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _judge_url(tournament, stage.league, stage, run)
    assert client.get(url).context["locked"] is False

    signed = RescueRun.objects.get(pk=run.pk)
    signed.status = locked_status
    signed.score = signed.raw_score = 42
    signed.save()

    resp = client.post(url, {"score": 999, "minutes": 1, "seconds": 0})

    assert resp.status_code in (302, 303)
    errors = [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]
    assert errors == ["This run is locked and can no longer be judged."]
    run.refresh_from_db()
    assert (run.status, run.score, run.time_seconds) == (locked_status, 42, 0)


def test_stale_judge_retains_the_draft_after_another_judge_scores(client, world):
    tournament, stage = world
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _judge_url(tournament, stage.league, stage, run)
    data = {"score": 340, "minutes": 7, "seconds": 23, "version": run.version}
    assert client.post(url, data).status_code == 302
    response = client.post(url, data | {"score": 300})
    assert response.status_code == 409
    assert response.context["draft"]["Score"] == "300"
    run.refresh_from_db()
    assert (run.score, run.raw_score, run.time_seconds) == (340, 340, 7 * 60 + 23)
    assert run.status == RescueRun.Status.SCORED and run.judge_log["manual_entry"] is True


# The page of judge_simulation.html as far as its script reads it, with a clock the test moves.
STOPWATCH = """
const fs = require("fs");
const element = (value) => ({
  value, textContent: "", dataset: {}, on: {}, classList: {add() {}, remove() {}},
  addEventListener(name, fn) { (this.on[name] = this.on[name] || []).push(fn); },
  fire(name) { (this.on[name] || []).forEach((fn) => fn()); },
});
const score = element("0"), minutes = element("1"), seconds = element("0");
const toggle = element(), found = {"[name=score]": score, "[name=minutes]": minutes, "[name=seconds]": seconds};
const form = {querySelector: (s) => found[s]};
const root = {dataset: {}, querySelector: (s) => (
  s === "[data-simulation-judge-form]" ? form : s === "[data-clock-toggle]" ? toggle : element())};
global.document = {querySelector: () => root};
global.window = {setTimeout() {}, clearTimeout() {}};
let now = 0;
Date.now = () => now;
eval(fs.readFileSync("static/js/rescue_judge_simulation.js", "utf8"));
minutes.value = "3"; minutes.fire("input");
toggle.fire("click"); now += 5000; toggle.fire("click");
const first = `${minutes.value}:${seconds.value}`;
toggle.fire("click");
console.log(JSON.stringify([first, `${minutes.value}:${seconds.value}`]));
"""


def test_the_stopwatch_goes_on_from_a_typed_time():
    # The clock writes its time to the inputs when it starts and every second after.
    assert run_node(STOPWATCH) == ["3:0", "3:5"]
