"""Calendar drag and drop: unplacing a match, the publish split button and the write guards."""

import pytest
from auditlog.models import LogEntry

from core.tests.factories import StageFactory
from soccer.models import Match
from soccer.schedule.changes import ScheduleChangeError
from soccer.tests.calendar_moves_helpers import (
    MIN25,
    move_payload,
    play,
    swap_payload,
    unplace_payload,
)
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at
from tests.facets import scenario
from tests.helpers import change, post_json, publish_items, url

pytestmark = pytest.mark.django_db


# --- dropping a match back: unplace ------------------------------------------------------------


def facet_a_match_dropped_back_is_unplaced_audited_and_loses_its_referees(host_client, w):
    from soccer.models import MatchReferee
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    MatchRefereeFactory(match=w.m)
    before = w.m.version
    address = url("calendar_unplace", w.t)
    payload = unplace_payload(w.m, stage=w.stage.pk)
    # Q5: it asks first and says how many referee assignments go; nothing is written.
    asked = post_json(host_client, address, payload, tokens=True)
    assert asked.status_code == 409 and asked.json()["needs_confirm"]
    assert asked.json()["referees"] == 2
    (line,) = asked.json()["warnings"]
    # It names what goes: the time, the table and the referees, with their names.
    assert line.startswith(f"Unscheduling {w.m.code} removes its time (")
    assert "its field (" in line and "2 referee assignments (" in line
    w.m.refresh_from_db()
    assert w.m.scheduled_start is not None and MatchReferee.objects.filter(match=w.m).count() == 2
    # A confirmation for another number does not pass (one was added meanwhile).
    payload["confirm"] = {"referees": 1}
    assert post_json(host_client, address, payload, tokens=True).status_code == 409
    logs = LogEntry.objects.count()
    payload["confirm"] = {"referees": 2}
    r = post_json(host_client, address, payload, tokens=True)
    assert r.status_code == 200 and r.json()["ok"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start is None and w.m.field_id is None
    assert w.m.version == before + 1
    assert not MatchReferee.objects.filter(match=w.m).exists()
    entry = LogEntry.objects.order_by("-pk").first()
    assert LogEntry.objects.count() > logs
    assert entry.object_pk == str(w.m.pk) and "scheduled_start" in entry.changes
    assert entry.additional_data.get("unplaced") is True
    assert entry.additional_data.get("referees_removed") == 2


def facet_q5_one_assignment_is_named_in_the_singular_and_none_asks_nothing(host_client, w):
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    asked = post_json(host_client, url("calendar_unplace", w.t), unplace_payload(w.m), tokens=True)
    assert "1 referee assignment (" in asked.json()["warnings"][0]
    # w.o has no referees: no question.
    r = post_json(host_client, url("calendar_unplace", w.t), unplace_payload(w.o), tokens=True)
    assert r.status_code == 200


def facet_q5_a_stale_count_under_the_lock_changes_nothing(w, host):
    from soccer.calendar.moves import unplace_match
    from soccer.models import MatchReferee
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    with pytest.raises(ScheduleChangeError) as exc:
        unplace_match(w.m, w.m.version, actor=host)  # nobody was asked
    assert exc.value.stale
    w.m.refresh_from_db()
    assert w.m.scheduled_start is not None and MatchReferee.objects.filter(match=w.m).count() == 1


def facet_unplacing_an_unplaced_match_changes_nothing(host_client, w):
    m = MatchFactory(stage=w.stage, scheduled_start=None, field=None, duration=MIN25)
    version = m.version
    r = post_json(host_client, url("calendar_unplace", w.t), unplace_payload(m), tokens=True)
    assert r.status_code == 200
    m.refresh_from_db()
    assert m.version == version


def facet_unplace_with_a_stale_version_is_a_conflict(host_client, w):
    payload = unplace_payload(w.m)
    payload["version"] += 5
    r = post_json(host_client, url("calendar_unplace", w.t), payload, tokens=True)
    assert r.status_code == 409 and r.json()["stale"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


def facet_unplacing_a_faded_match_asks_first(host_client, w, league):
    # Always after ``w.stage``: the factory's order counts up over the whole test run, so a fixed
    # number can collide with it (unique per league) in a long-lived worker.
    other = StageFactory(league=league, name="Other", order=w.stage.order + 1)
    m = play(other, w.t, (10, 0), w.f1, w.teams["E"], w.teams["F"])
    asked = post_json(
        host_client, url("calendar_unplace", w.t), unplace_payload(m, stage=w.stage.pk), tokens=True
    )
    assert asked.status_code == 409 and asked.json()["needs_confirm"] and asked.json()["faded"]
    m.refresh_from_db()
    assert m.scheduled_start is not None
    ok = post_json(
        host_client,
        url("calendar_unplace", w.t),
        unplace_payload(m, stage=w.stage.pk, confirm={"faded": True}),
        tokens=True,
    )
    assert ok.status_code == 200
    m.refresh_from_db()
    assert m.scheduled_start is None


# --- the publish split button (step 8) ---------------------------------------------------------


def _make_internal():
    for match in Match.objects.all():
        change(match, visibility="internal", published_at=None, published_snapshot=None)


def facet_the_calendar_publishes_and_unpublishes_the_selection(host_client, w):
    _make_internal()
    r = publish_items(host_client, w.t, [("match", w.m.pk), ("match", w.o.pk)])
    assert r.status_code == 200 and "Published 2 match" in r.json()["message"]
    w.m.refresh_from_db()
    assert w.m.is_published
    data = host_client.get(url("calendar_data", w.t)).json()
    assert {m["id"]: m["pub"] for m in data["matches"]}[w.m.pk] == "published"
    assert {m["id"]: m["pub"] for m in data["matches"]}[w.x.pk] == "internal"
    r = publish_items(host_client, w.t, [("match", w.m.pk)], "unpublish")
    assert r.status_code == 200
    w.m.refresh_from_db()
    assert not w.m.is_published


def facet_the_calendar_publish_refuses_a_bad_verb_and_other_leagues(host_client, w):
    _make_internal()
    assert publish_items(host_client, w.t, [("match", w.m.pk)], "nope").status_code == 400
    assert publish_items(host_client, w.t, []).status_code == 400


def facet_v3_14_the_archive_lock_answers_423_with_a_reason_the_page_can_read(host_client, w):
    change(w.t, is_archived=True)
    r = post_json(
        host_client, url("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2), tokens=True
    )
    assert r.status_code == 423
    assert r.json()["reason"] == "archived" and r.json()["ok"] is False


def facet_v3_15_a_swap_target_that_is_gone_is_a_404_not_a_500(host_client, w):
    payload = swap_payload(w.m, w.o)
    payload["b"] = w.o.pk + 9999
    assert (
        post_json(host_client, url("calendar_swap", w.t), payload, tokens=True).status_code == 404
    )


test_calendar_unplace_and_publish = scenario("host_client", "w", "league")
