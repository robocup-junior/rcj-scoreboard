"""Points-only is an explicit replay setting; omitted order keeps defaults."""

import pytest

from core.activity.audit import audit_context
from core.models import default_tiebreak_order
from core.tests.factories import UserFactory
from soccer.catigoal.replay import REPLAY_MARKER, Replay
from soccer.catigoal.replay_input import FORMAT

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("order", [[], None, ["goals_scored"]])
def test_replay_setup_distinguishes_explicit_empty_and_omitted_order(order):
    league = {"name": "Replay league", "abbrev": "L", "teams": [], "stages": []}
    if order is not None:
        league["tiebreak_order"] = order
    data = {
        "format": FORMAT,
        "source": {"slug": "ordinary-developer-regression"},
        "tournament": {
            "name": "Synthetic",
            "timezone": "UTC",
            "days": [{"date": "2026-11-01", "starts": "09:00", "ends": "17:00"}],
        },
        "leagues": [league],
        "fields": [],
        "referees": [],
    }
    replay = Replay(data, slug="replay-tiebreak-test", actor=UserFactory())
    with audit_context(actor=replay.actor, additional_data={REPLAY_MARKER: True}):
        replay._setup()
    assert replay.leagues["L"].league.tiebreak_order == (
        default_tiebreak_order() if order is None else order
    )
