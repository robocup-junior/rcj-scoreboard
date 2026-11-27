"""Rescue schedule: the generator, CSV import and execute."""

import io
from datetime import date, time
from zoneinfo import ZoneInfo

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse

from core.tests.factories import TeamFactory, TournamentFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRoundFactory
from rescue.tests.views_helpers import (
    _maps_url,
    _rescue_league,
    _run_stage,
    _schedule_url,
    _staff,
)
from rescue.views.schedule import _SESSION_PREVIEW_KEY

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Schedule generator: form validation, preview, execute
# ---------------------------------------------------------------------------


def _seed_schedule_inputs(tournament, stage, n_teams=4, n_rounds=4, n_fields=2, n_maps=4):
    teams = [TeamFactory(league=stage.league, name=f"Team{i}") for i in range(n_teams)]
    rounds = [RescueRoundFactory(tournament=tournament, name=f"R{i}") for i in range(n_rounds)]
    fields = [RescueFieldFactory(tournament=tournament, name=f"F{i}") for i in range(n_fields)]
    maps = [RescueMapFactory(stage=stage, name=f"M{i}") for i in range(n_maps)]
    return teams, rounds, fields, maps


def test_generator_preview_then_execute_creates_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(tournament, stage)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 0  # not committed yet

    resp = client.get(_schedule_url(tournament, stage.league, stage))
    assert b"Preview" in resp.content

    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "execute"})
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 16


@pytest.mark.parametrize("tz_name", ["Europe/Berlin", "America/Los_Angeles"])
def test_generator_interprets_start_time_in_tournament_timezone(client, tz_name):
    # Regression for #252: the entered start time was read as UTC, so a
    # Berlin "09:00" was stored as 09:00 UTC (11:00 local).
    tournament = TournamentFactory(is_public=False, timezone=tz_name)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=2, n_fields=1, n_maps=2
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)

    resp = client.post(
        url,
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2027-04-03T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code in (302, 303)
    resp = client.post(url, {"action": "execute"})
    assert resp.status_code in (302, 303)

    tz = ZoneInfo(tz_name)
    by_date = {}
    for start in RescueRun.objects.filter(stage=stage).values_list("start_time", flat=True):
        local = start.astimezone(tz)
        by_date.setdefault(local.date(), []).append(local.time())
    assert {d: min(times) for d, times in by_date.items()} == {
        date(2027, 4, 3): time(9, 0),
        date(2027, 4, 4): time(10, 0),
    }


def test_generator_shows_tournament_timezone_for_start_time(client):
    tournament = TournamentFactory(is_public=False, timezone="Europe/Berlin")
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))
    resp = client.get(_schedule_url(tournament, stage.league, stage))
    assert "Time zone: Europe/Berlin." in resp.content.decode()


def test_generator_rejects_mismatched_rounds_and_maps(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(tournament, stage, n_rounds=4, n_maps=2)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code == 400
    assert b"must match" in resp.content
    assert RescueRun.objects.filter(stage=stage).count() == 0


def test_execute_without_preview_shows_error(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        _schedule_url(tournament, stage.league, stage), {"action": "execute"}, follow=True
    )
    assert b"Nothing to execute" in resp.content


def test_csv_import_preview_then_execute(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league, name="Team0")
    round_ = RescueRoundFactory(tournament=tournament, name="R1")
    field = RescueFieldFactory(tournament=tournament, name="F1")
    map_ = RescueMapFactory(stage=stage, name="M1")
    client.force_login(_staff(tournament, "rescue.committee"))

    csv_content = (
        "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
        f"{round_.name},{team.name},{map_.name},{field.name},2026-07-17T09:00,1\n"
    ).encode()
    upload = io.BytesIO(csv_content)
    upload.name = "schedule.csv"

    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code in (302, 303)

    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "execute"})
    assert resp.status_code in (302, 303)
    run = RescueRun.objects.get(stage=stage)
    assert run.team == team
    assert run.round == round_
    assert run.field == field
    assert run.map == map_
    data = LogEntry.objects.get_for_object(run).get().additional_data
    assert (data["source"], data["import"]) == ("import", "rescue_csv")
    assert data["involves"] == {"league_ids": [stage.league_id], "team_ids": [team.pk]}


def test_csv_import_rejects_missing_columns(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    upload = io.BytesIO(b"Round,Team\nR1,TeamA\n")
    upload.name = "bad.csv"
    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code == 400
    assert b"must have columns" in resp.content


def test_csv_import_with_nul_is_file_error_and_stashes_nothing(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    upload = io.BytesIO(
        b"Round,Team,Map,Field,StartTime,NormalizationGroupId\nR1,Team\x000,M1,F1,2026-07-17T09:00,1\n"
    )
    upload.name = "schedule.csv"
    resp = client.post(
        _schedule_url(tournament, stage.league, stage),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code == 400
    assert b"NUL" in resp.content
    assert f"{_SESSION_PREVIEW_KEY}:{stage.pk}" not in client.session
    assert RescueRun.objects.filter(stage=stage).count() == 0


def test_public_anonymous_cannot_generate_schedule(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "generate"})
    assert resp.status_code == 302


# ---------------------------------------------------------------------------
# Delete guards and schedule name validation
# ---------------------------------------------------------------------------


def test_csv_execute_skips_rows_with_unknown_team_or_round(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league, name="Team0")
    round_ = RescueRoundFactory(tournament=tournament, name="R1")
    field = RescueFieldFactory(tournament=tournament, name="F1")
    map_ = RescueMapFactory(stage=stage, name="M1")
    client.force_login(_staff(tournament, "rescue.committee"))

    csv_content = (
        "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
        f"{round_.name},Typo Team,{map_.name},{field.name},2026-07-17T09:00,1\n"
        f"Typo Round,{team.name},{map_.name},{field.name},2026-07-17T09:10,1\n"
        f",,{map_.name},{field.name},2026-07-17T09:20,1\n"
    ).encode()
    upload = io.BytesIO(csv_content)
    upload.name = "schedule.csv"
    client.post(
        _schedule_url(tournament, stage.league, stage), {"action": "import_csv", "file": upload}
    )
    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "execute"})

    runs = list(RescueRun.objects.filter(stage=stage))
    assert len(runs) == 1
    assert runs[0].team is None and runs[0].round is None
    warnings = " ".join(str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "warning")
    assert "Typo Team" in warnings
    assert "Typo Round" in warnings


def test_generator_keeps_runs_off_fields_the_league_may_not_use(client):
    """A rescue field linked to other leagues only is not offered, and a preview that names it
    (generated before the link changed, or imported) creates no run on it."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=2, n_fields=2, n_maps=2
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)
    data = {
        "action": "generate",
        "teams": [t.pk for t in teams],
        "rounds": [r.pk for r in rounds],
        "fields_": [f.pk for f in fields],
        "maps": [m.pk for m in maps],
        "days": 1,
        "slot_minutes": 12,
        "small_break_multiplier": 3,
        "lunch_minutes": 90,
        "start_time": "2026-07-17T09:00",
        "schedule_mode": "scrambled",
    }
    assert client.post(url, data).status_code in (302, 303)
    maze = _rescue_league(tournament, abbrev="RM", name="Rescue Maze")
    fields[1].leagues.add(maze)

    client.post(url, {"action": "execute"})

    runs = RescueRun.objects.filter(stage=stage)
    assert runs.exists()
    assert not runs.filter(field=fields[1]).exists()
    resp = client.post(url, data)
    assert resp.status_code == 400
    assert "fields_" in resp.context["form"].errors


def test_generator_keeps_runs_off_test_fields(client):
    """A test field is for practice: like auto-place, the generator never puts runs on it."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=2, n_fields=2, n_maps=2
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)
    data = {
        "action": "generate",
        "teams": [t.pk for t in teams],
        "rounds": [r.pk for r in rounds],
        "fields_": [f.pk for f in fields],
        "maps": [m.pk for m in maps],
        "days": 1,
        "slot_minutes": 12,
        "small_break_multiplier": 3,
        "lunch_minutes": 90,
        "start_time": "2026-07-17T09:00",
        "schedule_mode": "scrambled",
    }
    assert client.post(url, data).status_code in (302, 303)
    fields[1].is_test = True
    fields[1].save()

    client.post(url, {"action": "execute"})

    runs = RescueRun.objects.filter(stage=stage)
    assert runs.exists()
    assert not runs.filter(field=fields[1]).exists()
    assert client.post(url, data).status_code == 400


def test_generator_preview_shows_start_in_tournament_time_and_plain_round_names(client):
    tournament = TournamentFactory(is_public=False, timezone="Europe/Berlin")
    stage = _run_stage(tournament)
    teams, rounds, fields, maps = _seed_schedule_inputs(
        tournament, stage, n_teams=2, n_rounds=1, n_fields=1, n_maps=1
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _schedule_url(tournament, stage.league, stage)
    form = {
        "action": "generate",
        "teams": [t.pk for t in teams],
        "rounds": [r.pk for r in rounds],
        "fields_": [f.pk for f in fields],
        "maps": [m.pk for m in maps],
        "days": 1,
        "slot_minutes": 12,
        "small_break_multiplier": 3,
        "lunch_minutes": 90,
        "start_time": "2026-07-17T09:00",
        "schedule_mode": "scrambled",
    }
    client.post(url, form)

    html = client.get(url).content.decode()

    assert "<td>Fri 17 Jul 09:00</td>" in html
    assert "2026-07-17T09:00:00" not in html
    assert ">R0</option>" in html and f"{tournament}: R0" not in html
    assert "No rounds yet" not in html and "No maps yet" not in html


def test_schedule_page_links_to_rounds_and_maps_when_there_are_none(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    for tab in ("generator", "csv"):
        html = client.get(_schedule_url(tournament, stage.league, stage) + f"?tab={tab}").content
        html = html.decode()
        assert "No rounds yet." in html and "No maps yet." in html
        assert reverse("rescue:rounds", kwargs={"slug": tournament.slug}) in html
        assert _maps_url(tournament, stage.league, stage) in html
