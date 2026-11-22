"""The Rescue run page (#553): the team's day around the run, and saving a new time, field or
judge through the calendar's run move check (``rescue.run_page``)."""

import datetime
import re

import pytest
from django.urls import reverse

from core.models import StaffGrant, TeamEvent
from core.publish_state import set_published
from core.tests.factories import TeamFactory, UserFactory
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.test_views import _rescue_league, _run_stage
from soccer.tests.scheduling_helpers import at

pytestmark = pytest.mark.django_db


def page_url(run):
    league = run.stage.league
    return reverse(
        "rescue:stage_run",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": run.stage_id,
            "run_pk": run.pk,
        },
    )


def save(client, run, field, hhmm, **extra):
    """Post the page's form as a browser would: the run's day at ``hhmm`` on ``field``."""
    day = run.stage.league.tournament.start_date.isoformat()
    data = {
        "start_time": f"{day}T{hhmm}" if hhmm else "",
        "field": field.pk,
        "map": run.map_id,
        "judge": "",
        "version": run.version,
        **extra,
    }
    return client.post(page_url(run), data)


@pytest.fixture
def w(tournament):
    stage = _run_stage(tournament)
    w = type("W", (), {})()
    w.t, w.stage = tournament, stage
    w.f1 = RescueFieldFactory(tournament=tournament, name="Line 1")
    w.f2 = RescueFieldFactory(tournament=tournament, name="Line 2")
    w.ann, w.bob = (TeamFactory(league=stage.league, name=n) for n in ("Ann", "Bob"))
    w.run = RescueRunFactory(stage=stage, team=w.ann, field=w.f1, start_time=at(tournament, 10))
    w.other = RescueRunFactory(stage=stage, team=w.bob, field=w.f2, start_time=at(tournament, 11))
    return w


def _day_rows(html):
    """The team's day as text, one string per row."""
    listed = re.search(r"<ol class=\"run-day\"[^>]*>(.*?)</ol>", html, re.S).group(1)
    rows = re.findall(r"<li\b.*?</li>", listed, re.S)
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)).strip() for row in rows]


def test_the_page_lists_the_teams_day_in_time_order(host_client, w):
    later = RescueRunFactory(
        stage=w.stage, team=w.ann, field=w.f2, start_time=at(w.t, 14), map=w.run.map
    )
    talk = TeamEvent.objects.create(
        tournament=w.t,
        name="Interview",
        kind="interview",
        starts_at=at(w.t, 9),
        ends_at=at(w.t, 9, 30),
    )
    talk.teams.add(w.ann)
    set_published([talk], "publish")
    draft = TeamEvent.objects.create(
        tournament=w.t,
        name="Robot check",
        kind="interview",
        starts_at=at(w.t, 12),
        ends_at=at(w.t, 12, 15),
    )
    draft.teams.add(w.ann)
    tomorrow = TeamEvent.objects.create(
        tournament=w.t,
        name="Tomorrow",
        kind="interview",
        starts_at=at(w.t, 9) + datetime.timedelta(days=1),
        ends_at=at(w.t, 10) + datetime.timedelta(days=1),
    )
    tomorrow.teams.add(w.ann)

    r = host_client.get(page_url(w.run))

    assert r.status_code == 200
    html = r.content.decode()
    rows = _day_rows(html)
    # A run with no round holds its field for its map's time, at least ten minutes.
    assert [row.split(" ")[0] for row in rows] == [
        "09:00\u201309:30",
        "10:00\u201310:10",
        "12:00\u201312:15",
        "14:00\u201314:10",
    ]
    assert "Interview" in rows[0] and "Staff only" not in rows[0]
    assert "This run" in rows[1] and "Line 1" in rows[1]
    assert "Robot check" in rows[2] and "Staff only" in rows[2]
    assert f"/runs/{later.pk}/" in html
    assert "Bob" not in " ".join(rows)  # another team's run
    assert "Tomorrow" not in " ".join(rows)
    assert f'data-hide-item="run:{w.run.pk}"' in html


def test_the_run_page_has_no_judge_this_run_button(host_client, w):
    # Results are entered on the judge screens; the run page only plans the run.
    html = host_client.get(page_url(w.run)).content.decode()
    assert "Judge this run" not in html


def test_saving_a_new_time_and_field_moves_the_run(host_client, host, w):
    w.t.timezone = "Asia/Tokyo"
    w.t.save()
    w.run.refresh_from_db()

    r = save(host_client, w.run, w.f2, "13:00")

    assert r.status_code == 302, r.content.decode()
    assert r["Location"] == page_url(w.run)
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 13))
    page = host_client.get(page_url(w.run)).content.decode()
    assert f'value="{w.t.start_date.isoformat()}T13:00"' in page


def test_a_busy_field_asks_first_and_saves_when_confirmed(host_client, w):
    r = save(host_client, w.run, w.f2, "11:05")

    assert r.status_code == 400
    html = r.content.decode()
    assert "Line 2 already has run" in html
    assert 'name="confirm_blocked"' in html
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f1, at(w.t, 10))
    kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', html)

    r = save(host_client, w.run, w.f2, "11:05", confirm_kinds=kinds, confirm_blocked="1")

    assert r.status_code == 302
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 11, 5))


def test_a_field_the_league_may_not_use_is_refused(host_client, w):
    maze = _rescue_league(w.t, abbrev="RM", name="Rescue Maze")
    w.f2.leagues.add(maze)
    w.run.field = w.f2  # the run sits there already, so the page lists it
    w.run.save()
    w.run.refresh_from_db()

    r = save(host_client, w.run, w.f2, "13:00")

    assert r.status_code == 400
    assert "not a rescue field" in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 10)


def test_a_played_run_needs_the_stronger_confirmation(host_client, w):
    w.run.status = RescueRun.Status.SCORED
    w.run.save()
    w.run.refresh_from_db()

    r = save(host_client, w.run, w.f1, "13:00")
    assert r.status_code == 400
    html = r.content.decode()
    assert 'name="confirm_red"' in html
    kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', html)
    # The amber button does not cover a played run.
    r = save(host_client, w.run, w.f1, "13:00", confirm_kinds=kinds, confirm_blocked="1")
    assert r.status_code == 400

    r = save(host_client, w.run, w.f1, "13:00", confirm_kinds=kinds, confirm_red="1")
    assert r.status_code == 302
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 13)


def test_a_new_judge_is_checked_and_seated(host_client, w):
    judge = UserFactory(first_name="Jo", last_name="Judge")
    StaffGrant.objects.create(user=judge, tournament=w.t, role="rescue.judge")
    RunPerson.objects.create(run=w.other, user=judge, role="rescue.judge")

    # Jo judges the other run at 11:00: seating Jo on this run at 11:00 asks first.
    r = save(host_client, w.run, w.f1, "11:00", judge=f"user:{judge.pk}")
    assert r.status_code == 400
    html = r.content.decode()
    assert f"Jo Judge is already on run {w.other.pk} then." in html
    assert not RunPerson.objects.filter(run=w.run).exists()
    kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', html)

    r = save(
        host_client,
        w.run,
        w.f1,
        "11:00",
        judge=f"user:{judge.pk}",
        confirm_kinds=kinds,
        confirm_blocked="1",
    )
    assert r.status_code == 302
    assert list(RunPerson.objects.filter(run=w.run).values_list("user_id", "role")) == [
        (judge.pk, "rescue.judge")
    ]


def test_a_stale_page_is_refused(host_client, w):
    version = w.run.version
    w.run.save()  # someone else saved meanwhile

    r = save(host_client, w.run, w.f2, "13:00", version=version)

    assert r.status_code == 409
    assert "Someone changed this run" in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.field == w.f1


def test_the_calendar_and_the_runs_list_open_the_run_page(host_client, host, w):
    from core.calendar_page import build_calendar_data
    from core.mixins import staff_snapshot

    data = build_calendar_data(w.t, staff_snapshot(host, w.t))
    card = next(m for m in data["matches"] if m["kind"] == "run" and m["id"] == w.run.pk)
    assert card["url"] == page_url(w.run)
    runs = reverse(
        "rescue:stage_runs",
        kwargs={"slug": w.t.slug, "abbrev": w.stage.league.abbrev, "pk": w.stage.pk},
    )
    assert f'href="{page_url(w.run)}"' in host_client.get(runs).content.decode()


class _Viewer:
    """Someone who may only view the schedule of every league (no drafts, decision Q6)."""

    def caps(self, league=None):
        from core.roles import Cap

        return {Cap.SCHEDULE_VIEW} if league is not None else set()


def test_a_schedule_viewer_sees_published_items_only_as_published(w):
    from rescue.run_page import team_day

    talk = TeamEvent.objects.create(
        tournament=w.t,
        name="Interview",
        kind="interview",
        starts_at=at(w.t, 9),
        ends_at=at(w.t, 9, 30),
    )
    talk.teams.add(w.ann)
    set_published([talk], "publish")
    talk.name = "Interview (moved room)"  # an edit not published yet
    talk.save()
    draft = TeamEvent.objects.create(
        tournament=w.t,
        name="Robot check",
        kind="interview",
        starts_at=at(w.t, 12),
        ends_at=at(w.t, 12, 15),
    )
    draft.teams.add(w.ann)

    viewer = [row["title"] for row in team_day(w.run, _Viewer())]
    assert "Interview" in viewer
    assert "Interview (moved room)" not in viewer and "Robot check" not in viewer


def test_a_host_sees_drafts_and_working_values(host, w):
    from core.mixins import staff_snapshot
    from rescue.run_page import team_day

    draft = TeamEvent.objects.create(
        tournament=w.t,
        name="Robot check",
        kind="interview",
        starts_at=at(w.t, 12),
        ends_at=at(w.t, 12, 15),
    )
    draft.teams.add(w.ann)

    rows = team_day(w.run, staff_snapshot(host, w.t))
    assert any(row["title"] == "Robot check" and row["staff_only"] for row in rows)


def test_a_map_change_on_a_played_run_asks_the_stronger_confirmation(host_client, w):
    from rescue.tests.factories import RescueMapFactory

    other_map = RescueMapFactory(stage=w.stage)
    w.run.status = RescueRun.Status.SIGNED
    w.run.save()
    w.run.refresh_from_db()

    r = save(host_client, w.run, w.f1, "10:00", map=other_map.pk)

    assert r.status_code == 400
    assert 'name="confirm_red"' in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.map_id != other_map.pk


def test_seconds_on_the_stored_time_are_no_move(host_client, w):
    w.run.start_time = at(w.t, 10).replace(second=30)
    w.run.status = RescueRun.Status.SCORED
    w.run.save()
    w.run.refresh_from_db()

    r = save(host_client, w.run, w.f1, "10:00")  # nothing changed: no played question

    assert r.status_code == 302
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 10).replace(second=30)


def test_clearing_the_time_still_checks_the_new_field(host_client, w):
    maze = _rescue_league(w.t, abbrev="RM", name="Rescue Maze")
    w.f2.leagues.add(maze)
    r = save(host_client, w.run, w.f2, "")
    # Not listed for this league: the form refuses it before the move check.
    assert r.status_code == 400
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f1, at(w.t, 10))


def test_an_archived_tournament_refuses_the_save(host_client, w):
    w.t.is_archived = True
    w.t.archived_at = w.run.start_time
    w.t.save()

    r = save(host_client, w.run, w.f2, "13:00")

    assert r.status_code == 423
    w.run.refresh_from_db()
    assert w.run.field == w.f1


def test_a_longer_map_on_an_unplayed_run_checks_the_new_length(host_client, w):
    from rescue.tests.factories import RescueMapFactory

    w.run.map.duration_seconds = 600
    w.run.map.save()
    long_map = RescueMapFactory(stage=w.stage, duration_seconds=1800)
    RescueRunFactory(stage=w.stage, team=w.bob, field=w.f1, start_time=at(w.t, 10, 15))

    r = save(host_client, w.run, w.f1, "10:00", map=long_map.pk)

    assert r.status_code == 400
    assert "Line 1 already has run" in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.map_id != long_map.pk

    r = save(host_client, w.run, w.f1, "10:02", map=long_map.pk)

    assert r.status_code == 400
    assert "Line 1 already has run" in r.content.decode()


def test_a_longer_map_that_ends_after_the_fields_hours_asks_first(host_client, w):
    from rescue.tests.factories import RescueMapFactory
    from soccer.tests.factories import FieldAvailabilityFactory

    FieldAvailabilityFactory(field=w.f1, starts_at=datetime.time(9), ends_at=datetime.time(10, 15))
    w.run.map.duration_seconds = 600
    w.run.map.save()
    long_map = RescueMapFactory(stage=w.stage, duration_seconds=1800)

    r = save(host_client, w.run, w.f1, "10:00", map=long_map.pk)

    assert r.status_code == 400
    assert "Line 1 is not open for" in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.map_id != long_map.pk


def test_a_new_judge_alone_does_not_ask_about_the_fields_hours(host_client, w):
    from soccer.tests.factories import FieldAvailabilityFactory

    # The run at 10:00 is already outside the field's hours; only its judge changes.
    FieldAvailabilityFactory(field=w.f1, starts_at=datetime.time(13), ends_at=datetime.time(15))
    judge = UserFactory(first_name="Jo", last_name="Judge")
    StaffGrant.objects.create(tournament=w.t, user=judge, role="rescue.judge")

    r = save(host_client, w.run, w.f1, "10:00", judge=f"user:{judge.pk}")

    assert r.status_code == 302, r.content.decode()
    assert RunPerson.objects.filter(run=w.run, user=judge).exists()
