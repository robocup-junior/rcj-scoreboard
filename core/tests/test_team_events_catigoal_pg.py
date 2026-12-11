"""PostgreSQL: a CatiGoal re-import and a hand edit of an event serialise on the tournament lock (#435 E4).

The main thread holds the tournament row lock, as a manual event save does; the re-import in
a second thread waits behind it, then sees the edit and leaves that event alone.
"""

import pytest
from django.db import connection

from core.models import TeamEvent
from core.tests.factories import UserFactory
from core.tests.test_archive_under_lock_pg import race
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot
from soccer.tests.catigoal_fixtures import feed

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]

SLUG = "RCJI25"


def _import(**edits):
    params = ImportParams(region_slug="germany", slug=SLUG, default_country="BR")
    plan = build_plan(feed(SLUG, keep=(216,), **edits), params, load_snapshot(SLUG))
    return commit_plan(plan, params, actor=UserFactory())


def _republish(payload):
    for row in payload["matches"]:
        if row["number"] == 216:
            row.update(pitch="Room 9", last_published="2099-01-01T10:00:00")


def test_reimport_waits_for_a_hand_edit_then_leaves_the_edited_event_alone():
    _import()
    event = TeamEvent.objects.get(external_ref__catigoal__number=216)
    tournament = event.tournament

    def hand_edit():
        event.name = "Hand edited"  # the editor's write, inside the lock the main thread holds
        event.save()

    result = race(
        tournament, lambda: _import(edit_matches=_republish), archive=False, while_blocked=hand_edit
    )
    event.refresh_from_db()
    assert event.name == "Hand edited"
    assert any(w.kind == "event_hand_edited" for w in result.warnings)
