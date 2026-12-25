"""PostgreSQL: a CatiGoal re-import and a hand edit of an event serialise on the tournament lock (#435 E4).

The main thread holds the tournament row lock, as a manual event save does; the re-import in
a second thread waits behind it, then sees the edit and leaves that event alone.
"""

import pytest

from core.models import TeamEvent
from core.tests.factories import UserFactory
from soccer.catigoal import service
from soccer.catigoal.plan import ImportParams
from soccer.tests.catigoal_fixtures import feed
from tests.helpers import change, race

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.sweep,
]

SLUG = "RCJI25"


def _import(**edits):
    params = ImportParams(region_slug="germany", default_country="BR")
    return service.run(feed(SLUG, keep=(216,), **edits), params, actor=UserFactory())


def _republish(payload):
    for row in payload["matches"]:
        if row["number"] == 216:
            row.update(pitch="Room 9", last_published="2099-01-01T10:00:00")


def test_reimport_waits_for_a_hand_edit_then_leaves_the_edited_event_alone():
    _import()
    event = TeamEvent.objects.get(external_ref__catigoal__number=216)
    tournament = event.tournament

    def hand_edit():
        # the editor's write, inside the lock the main thread holds
        change(event, name="Hand edited")

    result = race(
        tournament, lambda: _import(edit_matches=_republish), archive=False, while_blocked=hand_edit
    )
    event.refresh_from_db()
    assert event.name == "Hand edited"
    assert any(w.kind == "event_hand_edited" for w in result.warnings)
