"""Calendar write regression using the ordinary scheduling paths."""

import datetime

import pytest

from core.tests.factories import make_event_block
from soccer.schedule import ripple
from soccer.tests.calendar_moves_helpers import api, post, shift_body, undone
from soccer.tests.ripple_helpers import _select, _url
from soccer.tests.ripple_helpers import chain as chain
from soccer.tests.scheduling_helpers import at

pytestmark = pytest.mark.django_db


def test_confirmed_shift_accepts_the_actual_soft_block_kind(host_client, stage, chain):
    tournament = stage.league.tournament
    make_event_block(
        tournament=tournament,
        kind="soft",
        scheduling="try",
        name="Soft interview band",
        date=tournament.start_date,
        starts_at=datetime.time(10, 15),
        ends_at=datetime.time(10, 40),
    )
    for interface in ("stage", "calendar"):
        with undone():
            _shift(host_client, stage, chain, tournament, interface)
        for match in chain:
            match.refresh_from_db()


def _shift(host_client, stage, chain, tournament, interface):
    result = ripple.preview(stage, _select(chain), 25)
    assert result.collisions and not result.errors
    if interface == "stage":
        host_client.post(
            _url(stage), {"action": "apply", "token": result.token, "confirm_blocked": "1"}
        )
    else:
        payload = shift_body(type("W", (), {"t": tournament})(), chain, 25)
        asked = post(host_client, api("calendar_shift", tournament), payload)
        assert asked.status_code == 409
        confirmed = post(
            host_client,
            api("calendar_shift", tournament),
            {
                **payload,
                "confirm": {
                    "shift": True,
                    "published": True,
                    "token": asked.json().get("token", ""),
                },
            },
        )
        assert confirmed.status_code == 200, confirmed.content
    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(tournament, 9, 25)
    assert any(c.kind == "soft_block" for c in result.collisions)
