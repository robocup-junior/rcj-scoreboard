"""The Rescue run page (#553): the team's day around the run, and saving a new time, field or
judge through the calendar's run move check (``rescue.run_page``)."""

import datetime
import re

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.publish.state import set_published
from core.roles import Cap
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue.models import RescueRun, RunPerson
from rescue.run_page import team_day
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import _rescue_league, _run_stage
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import at
from tests.helpers import give_permission, make_caller, pick_rows
from tests.world import module_world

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


class World:
    pass


def build_world():
    """A Line stage with two fields and two runs (Ann on Line 1 at 10:00, Bob on Line 2 at 11:00)
    and a host."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    w = World()
    w.t, w.stage = tournament, stage
    w.f1 = RescueFieldFactory(tournament=tournament, name="Line 1")
    w.f2 = RescueFieldFactory(tournament=tournament, name="Line 2")
    w.ann, w.bob = (TeamFactory(league=stage.league, name=n) for n in ("Ann", "Bob"))
    w.run = RescueRunFactory(stage=stage, team=w.ann, field=w.f1, start_time=at(tournament, 10))
    w.other = RescueRunFactory(stage=stage, team=w.bob, field=w.f2, start_time=at(tournament, 11))
    w.host = make_caller("host", tournament)
    return w


w = module_world(build_world)


@pytest.fixture
def host_client(client, w):
    client.force_login(w.host)
    return client


def _day_rows(html):
    """The team's day as text, one string per row."""
    listed = re.search(r"<ol class=\"run-day\"[^>]*>(.*?)</ol>", html, re.S).group(1)
    rows = re.findall(r"<li\b.*?</li>", listed, re.S)
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)).strip() for row in rows]


class _Viewer:
    """Someone who may only view the schedule of every league (no drafts, decision Q6)."""

    def caps(self, league=None):
        return {Cap.SCHEDULE_VIEW} if league is not None else set()


def _item(w, name, start, end, team):
    item = TeamEvent.objects.create(
        tournament=w.t, name=name, kind="interview", starts_at=start, ends_at=end
    )
    item.teams.add(team)
    return item


def test_the_page_lists_the_teams_day_in_time_order_and_its_field_and_map_lists_in_natural_order(
    host_client, w
):
    later = RescueRunFactory(
        stage=w.stage, team=w.ann, field=w.f2, start_time=at(w.t, 14), map=w.run.map
    )
    talk = _item(w, "Interview", at(w.t, 9), at(w.t, 9, 30), w.ann)
    set_published([talk], "publish")
    _item(w, "Robot check", at(w.t, 12), at(w.t, 12, 15), w.ann)  # a draft
    day = datetime.timedelta(days=1)
    _item(w, "Tomorrow", at(w.t, 9) + day, at(w.t, 10) + day, w.ann)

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

    # a schedule viewer sees published items only as published
    talk.name = "Interview (moved room)"  # an edit not published yet
    talk.save()
    viewer = [row["title"] for row in team_day(w.run, _Viewer())]
    assert "Interview" in viewer
    assert "Interview (moved room)" not in viewer and "Robot check" not in viewer

    # R2 before R10: the field and map lists
    line10 = RescueFieldFactory(tournament=w.t, name="Line 10")
    for name in ("Map 10", "Map 2"):
        RescueMapFactory(stage=w.stage, name=name)
    page = host_client.get(page_url(w.run)).content.decode()
    fields = [value for value, _, _ in pick_rows(page, "field") if value]
    assert fields == [str(f.pk) for f in (w.f1, w.f2, line10)]
    maps = [label for _, label, _ in pick_rows(page, "map") if label.startswith("Map ")]
    assert maps == ["Map 2", "Map 10"]

    # a run without a map starts the map list empty, and saving the time keeps it so
    w.run.map = None
    w.run.save()
    page = host_client.get(page_url(w.run)).content.decode()
    assert not [row for row in pick_rows(page, "map") if row[2]]  # it must not take the first map
    r = save(host_client, w.run, w.f2, "13:00", map="")
    assert r.status_code == 400 and "required" in r.content.decode().lower()
    w.run.refresh_from_db()
    assert w.run.map_id is None and w.run.field == w.f1  # nothing was saved


def test_saving_the_page_checks_the_move_judge_and_played_run_and_asks_before_it_saves(
    host_client, w
):
    def kinds_of(response):
        return re.findall(r'name="confirm_kinds" value="([^"]+)"', response.content.decode())

    # a new judge is checked and seated: Jo judges the other run at 11:00
    judge = UserFactory(first_name="Jo", last_name="Judge")
    give_permission(judge, w.t, "rescue.judge")
    RunPerson.objects.create(run=w.other, user=judge, role="rescue.judge")
    r = save(host_client, w.run, w.f1, "11:00", judge=f"user:{judge.pk}")
    assert r.status_code == 400
    assert f"Jo Judge is already on run {w.other.reference} (Bob) then." in r.content.decode()
    assert not RunPerson.objects.filter(run=w.run).exists()
    r = save(
        host_client,
        w.run,
        w.f1,
        "11:00",
        judge=f"user:{judge.pk}",
        confirm_kinds=kinds_of(r),
        confirm_blocked="1",
    )
    assert r.status_code == 302
    assert list(RunPerson.objects.filter(run=w.run).values_list("user_id", "role")) == [
        (judge.pk, "rescue.judge")
    ]

    # a busy field asks first and saves when confirmed
    w.run.refresh_from_db()
    r = save(host_client, w.run, w.f2, "11:05")
    assert r.status_code == 400
    html = r.content.decode()
    assert "Line 2 already has run" in html
    assert 'name="confirm_blocked"' in html
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f1, at(w.t, 11))
    r = save(host_client, w.run, w.f2, "11:05", confirm_kinds=kinds_of(r), confirm_blocked="1")
    assert r.status_code == 302
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 11, 5))

    # a field the league may not use is refused, and clearing the time still checks the new field
    maze = _rescue_league(w.t, abbrev="RM", name="Rescue Maze")
    w.f2.leagues.add(maze)
    r = save(host_client, w.run, w.f2, "13:00")
    assert r.status_code == 400
    assert "not a rescue field" in r.content.decode()
    elsewhere = RescueFieldFactory(tournament=w.t, name="Maze 1")
    elsewhere.leagues.add(maze)
    assert save(host_client, w.run, elsewhere, "").status_code == 400
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 11, 5))

    # a played run needs the stronger confirmation; the amber button does not cover it
    w.run.status = RescueRun.Status.SCORED
    w.run.save()
    w.run.refresh_from_db()
    r = save(host_client, w.run, w.f1, "13:00")
    assert r.status_code == 400
    assert 'name="confirm_red"' in r.content.decode()
    kinds = kinds_of(r)
    r = save(host_client, w.run, w.f1, "13:00", confirm_kinds=kinds, confirm_blocked="1")
    assert r.status_code == 400
    r = save(host_client, w.run, w.f1, "13:00", confirm_kinds=kinds, confirm_red="1")
    assert r.status_code == 302
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 13)

    # a map change on a played run asks the stronger confirmation too
    other_map = RescueMapFactory(stage=w.stage)
    w.run.status = RescueRun.Status.SIGNED
    w.run.save()
    w.run.refresh_from_db()
    r = save(host_client, w.run, w.f1, "13:00", map=other_map.pk)
    assert r.status_code == 400
    assert 'name="confirm_red"' in r.content.decode()
    w.run.refresh_from_db()
    assert w.run.map_id != other_map.pk

    # seconds on the stored time are no move: nothing changed, no played question
    w.run.start_time = at(w.t, 13).replace(second=30)
    w.run.status = RescueRun.Status.SCORED
    w.run.save()
    w.run.refresh_from_db()
    assert save(host_client, w.run, w.f1, "13:00").status_code == 302
    w.run.refresh_from_db()
    assert w.run.start_time == at(w.t, 13).replace(second=30)

    # a stale page is refused
    version = w.run.version
    w.run.save()  # someone else saved meanwhile
    r = save(host_client, w.run, w.f1, "13:00", version=version)
    assert r.status_code == 409
    assert "Someone changed this run" in r.content.decode()

    # a new judge alone does not ask about the field's hours: the run at 10:00 is already
    # outside them
    FieldAvailabilityFactory(field=w.f1, starts_at=datetime.time(13), ends_at=datetime.time(15))
    third = RescueRunFactory(stage=w.stage, team=w.bob, field=w.f1, start_time=at(w.t, 10))
    jo2 = UserFactory(first_name="Jo", last_name="Second")
    give_permission(jo2, w.t, "rescue.judge")
    r = save(host_client, third, w.f1, "10:00", judge=f"user:{jo2.pk}")
    assert r.status_code == 302, r.content.decode()
    assert RunPerson.objects.filter(run=third, user=jo2).exists()

    # a new time and field move the run (the time is the tournament's, here Tokyo's)
    w.t.timezone = "Asia/Tokyo"
    w.t.save()
    w.run.refresh_from_db()
    w.run.status = RescueRun.Status.PENDING
    w.run.save()
    w.f2.leagues.clear()
    r = save(host_client, w.run, w.f2, "13:00")
    assert r.status_code == 302, r.content.decode()
    assert r["Location"] == page_url(w.run)
    w.run.refresh_from_db()
    assert (w.run.field, w.run.start_time) == (w.f2, at(w.t, 13))
    page = host_client.get(page_url(w.run)).content.decode()
    assert f'value="{w.t.start_date.isoformat()}T13:00"' in page

    # an archived tournament refuses the save
    w.t.is_archived = True
    w.t.archived_at = w.run.start_time
    w.t.save()
    w.run.refresh_from_db()
    assert save(host_client, w.run, w.f1, "14:00").status_code == 423
    w.run.refresh_from_db()
    assert w.run.field == w.f2
