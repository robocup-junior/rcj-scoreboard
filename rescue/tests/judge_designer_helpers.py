"""What the judge screen designer's tests share: the posts the page makes and the bodies they carry."""

import copy
import json
from pathlib import Path

from rescue.tests.rules_helpers import host_client, stage_url

DESIGNER = "rescue:stage_judge_screen"
DATA = "rescue:stage_judge_screen_data"


LOOP_SCREENS = Path(__file__).with_name("fixtures") / "judge_loop_screens.json"


def post_json(client, stage, body):
    return client.post(stage_url(DATA, stage), json.dumps(body), content_type="application/json")


def opened(client, stage):
    """What the page hands the script (``#jd-data``), as a host's browser would read it."""
    host_client(client, stage.league.tournament)
    return client.get(stage_url(DESIGNER, stage)).context["design"]


def save_body(design, **changes):
    """The body of a Save of the page as opened, with ``changes`` (layout, controls) applied."""
    body = {
        "action": "save",
        "layout": copy.deepcopy(design["bundle"]["screen"]),
        "controls": copy.deepcopy(design["bundle"]["controls"]),
        "tokens": design["tokens"],
    }
    return {**body, **changes}


def reached(body):
    return body["controls"]["reached"]


def labelled(body, ident):
    return next(b for b in body["layout"]["blocks"] if b["id"] == ident)


def tile(body, ref, device="land", page="scoring"):
    return next(t for t in body["layout"]["layouts"][page][device] if t["ref"] == ref)


def flow_node(body, node, key="sc_stretch"):
    return next(n for n in body["layout"]["flows"][key]["nodes"] if n["id"] == node)


def use_template(client, stage, template):
    """Choose ``template`` (a row, or ``"empty"``) in the designer's Template pick list and Save it: the draft
    the server answers for the choice, then the Save of that draft. Returns the Save's response."""
    design = opened(client, stage)
    value = template if template == "empty" else template.pk
    draft = post_json(
        client,
        stage,
        {"action": "template", "template": value, "layout": design["bundle"]["screen"]},
    )
    assert draft.status_code == 200, draft.content
    return post_json(
        client, stage, save_body(design, layout=draft.json()["layout"], template=value)
    )
