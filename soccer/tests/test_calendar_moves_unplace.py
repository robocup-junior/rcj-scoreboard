"""Calendar drag and drop: unplacing a match, the publish split button and the write guards."""

import pytest
from auditlog.models import LogEntry

from core.tests.factories import StageFactory
from soccer.models import Match
from soccer.schedule.changes import ScheduleChangeError
from soccer.tests.calendar_moves_helpers import (
    MIN25,
    api,
    move_payload,
    play,
    post,
    swap_payload,
    unplace_payload,
)
from soccer.tests.calendar_moves_helpers import w as w
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at

pytestmark = pytest.mark.django_db


# --- dropping a match back: unplace ------------------------------------------------------------


def test_a_match_dropped_back_is_unplaced_audited_and_loses_its_referees(host_client, w):
    from soccer.models import MatchReferee
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    MatchRefereeFactory(match=w.m)
    before = w.m.version
    url = api("calendar_unplace", w.t)
    payload = unplace_payload(w.m, stage=w.stage.pk)
    # Q5: it asks first and says how many referee assignments go; nothing is written.
    asked = post(host_client, url, payload)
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
    assert post(host_client, url, payload).status_code == 409
    logs = LogEntry.objects.count()
    payload["confirm"] = {"referees": 2}
    r = post(host_client, url, payload)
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


def test_q5_one_assignment_is_named_in_the_singular_and_none_asks_nothing(host_client, w):
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    asked = post(host_client, api("calendar_unplace", w.t), unplace_payload(w.m))
    assert "1 referee assignment (" in asked.json()["warnings"][0]
    # w.o has no referees: no question.
    r = post(host_client, api("calendar_unplace", w.t), unplace_payload(w.o))
    assert r.status_code == 200


def test_q5_a_stale_count_under_the_lock_changes_nothing(w, host):
    from soccer.calendar.moves import unplace_match
    from soccer.models import MatchReferee
    from soccer.tests.factories import MatchRefereeFactory

    MatchRefereeFactory(match=w.m)
    with pytest.raises(ScheduleChangeError) as exc:
        unplace_match(w.m, w.m.version, actor=host)  # nobody was asked
    assert exc.value.stale
    w.m.refresh_from_db()
    assert w.m.scheduled_start is not None and MatchReferee.objects.filter(match=w.m).count() == 1


def test_unplacing_an_unplaced_match_changes_nothing(host_client, w):
    m = MatchFactory(stage=w.stage, scheduled_start=None, field=None, duration=MIN25)
    version = m.version
    r = post(host_client, api("calendar_unplace", w.t), unplace_payload(m))
    assert r.status_code == 200
    m.refresh_from_db()
    assert m.version == version


def test_unplace_with_a_stale_version_is_a_conflict(host_client, w):
    payload = unplace_payload(w.m)
    payload["version"] += 5
    r = post(host_client, api("calendar_unplace", w.t), payload)
    assert r.status_code == 409 and r.json()["stale"]
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


def test_unplacing_a_faded_match_asks_first(host_client, w, league):
    # Always after ``w.stage``: the factory's order counts up over the whole test run, so a fixed
    # number can collide with it (unique per league) in a long-lived worker.
    other = StageFactory(league=league, name="Other", order=w.stage.order + 1)
    m = play(other, w.t, (10, 0), w.f1, w.teams["E"], w.teams["F"])
    asked = post(host_client, api("calendar_unplace", w.t), unplace_payload(m, stage=w.stage.pk))
    assert asked.status_code == 409 and asked.json()["needs_confirm"] and asked.json()["faded"]
    m.refresh_from_db()
    assert m.scheduled_start is not None
    ok = post(
        host_client,
        api("calendar_unplace", w.t),
        unplace_payload(m, stage=w.stage.pk, confirm={"faded": True}),
    )
    assert ok.status_code == 200
    m.refresh_from_db()
    assert m.scheduled_start is None


def test_unplace_respects_the_league_and_the_archive_lock(client_for, host_client, w):
    committee = client_for("rescue.committee")
    r = post(committee, api("calendar_unplace", w.t), unplace_payload(w.m))
    assert r.status_code in (403, 404)
    w.t.is_archived = True
    w.t.save()
    r = post(host_client, api("calendar_unplace", w.t), unplace_payload(w.m))
    assert r.status_code == 423
    w.m.refresh_from_db()
    assert w.m.scheduled_start == at(w.t, 9)


# --- the publish split button (step 8) ---------------------------------------------------------


def _make_internal():
    for match in Match.objects.all():
        match.visibility, match.published_at, match.published_snapshot = "internal", None, None
        match.save()


def test_the_calendar_publishes_and_unpublishes_the_selection(host_client, w):
    _make_internal()
    url = api("calendar_publish", w.t)
    r = post(host_client, url, {"verb": "publish", "matches": [w.m.pk, w.o.pk]})
    assert r.status_code == 200 and "Published 2 match" in r.json()["message"]
    w.m.refresh_from_db()
    assert w.m.is_published
    data = host_client.get(api("calendar_data", w.t)).json()
    assert {m["id"]: m["pub"] for m in data["matches"]}[w.m.pk] == "published"
    assert {m["id"]: m["pub"] for m in data["matches"]}[w.x.pk] == "internal"
    r = post(host_client, url, {"verb": "unpublish", "matches": [w.m.pk]})
    assert r.status_code == 200
    w.m.refresh_from_db()
    assert not w.m.is_published


def test_the_calendar_publish_refuses_a_bad_verb_and_other_leagues(client_for, host_client, w):
    _make_internal()
    url = api("calendar_publish", w.t)
    assert post(host_client, url, {"verb": "nope", "matches": [w.m.pk]}).status_code == 400
    assert post(host_client, url, {"verb": "publish", "matches": []}).status_code == 400
    committee = client_for("rescue.committee")
    assert post(committee, url, {"verb": "publish", "matches": [w.m.pk]}).status_code in (
        400,
        403,
        404,
    )
    w.m.refresh_from_db()
    assert not w.m.is_published
    w.t.is_archived = True
    w.t.save()
    assert post(host_client, url, {"verb": "publish", "matches": [w.m.pk]}).status_code == 423


def test_the_calendar_page_carries_the_shared_publish_split_button(host_client, w):
    html = host_client.get(api("calendar", w.t)).content.decode()
    assert "data-calendar-publish" in html and "data-split-button" in html
    assert 'value="hide_placeholders"' in html


def test_v3_19_the_write_views_do_not_pretend_to_lock_in_a_shadowed_mixin():
    from core.archive_views import TournamentLockedPostMixin
    from core.views import calendar_event_api, calendar_match_api

    for module, name in (
        (calendar_match_api, "CalendarMoveView"),
        (calendar_match_api, "CalendarSwapView"),
        (calendar_match_api, "CalendarUnplaceView"),
        (calendar_event_api, "CalendarEventMoveView"),
    ):
        view = getattr(module, name)
        # The mixin's post() would be shadowed by the view's own, so it must not be listed.
        assert not issubclass(view, TournamentLockedPostMixin), name


def test_v3_14_the_archive_lock_answers_423_with_a_reason_the_page_can_read(host_client, w):
    w.t.is_archived = True
    w.t.save()
    r = post(host_client, api("calendar_move", w.t), move_payload(w, w.m, "11:05", w.f2))
    assert r.status_code == 423
    assert r.json()["reason"] == "archived" and r.json()["ok"] is False


def test_v3_15_a_swap_target_that_is_gone_is_a_404_not_a_500(host_client, w):
    payload = swap_payload(w.m, w.o)
    payload["b"] = w.o.pk + 9999
    assert post(host_client, api("calendar_swap", w.t), payload).status_code == 404
