"""Calendar write regression using the ordinary scheduling paths."""

import datetime

import pytest

from core.tests.factories import make_event_block
from soccer.schedule import ripple
from soccer.tests.calendar_moves_helpers import shift_body
from soccer.tests.ripple_helpers import chain, versions
from soccer.tests.scheduling_helpers import at
from tests.helpers import post_json, url

pytestmark = pytest.mark.django_db


def test_confirmed_shift_accepts_the_actual_soft_block_kind(host_client, tournament, stage):
    matches = chain(tournament, stage)
    make_event_block(
        tournament=tournament,
        kind="soft",
        scheduling="try",
        name="Soft interview band",
        date=tournament.start_date,
        starts_at=datetime.time(10, 15),
        ends_at=datetime.time(10, 40),
    )
    result = ripple.preview(stage, versions(matches), 25)
    assert not result.errors and any(c.kind == "soft_block" for c in result.collisions)

    address = url("calendar_shift", tournament)
    payload = shift_body(None, matches, 25)
    asked = post_json(host_client, address, payload, tokens=True)
    assert asked.status_code == 409
    confirm = {"shift": True, "published": True, "token": asked.json()["token"]}
    confirmed = post_json(host_client, address, {**payload, "confirm": confirm}, tokens=True)

    assert confirmed.status_code == 200, confirmed.content
    matches[0].refresh_from_db()
    assert matches[0].scheduled_start == at(tournament, 9, 25)
