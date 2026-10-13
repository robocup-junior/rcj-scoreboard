"""Regression tests for Rescue Simulation stage wiring: maps/runs/schedule/
ranking now work for Simulation exactly like Line/Maze, minus the map
concept the source CMS never had for Simulation
(``models/simRun.js`` carries no ``map`` field).

Companion to ``rescue/tests/test_models.py`` (map/run model validation),
``rescue/tests/test_schedule_generator.py`` (pure generator function), and
``rescue/tests/test_views.py`` (map/schedule/run views) -- this file covers
the specific Simulation cross-cuts those files' Line/Maze-focused fixtures
don't exercise.
"""

import io
from datetime import datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueMap, RescueRun
from rescue.run_writes import run_version
from rescue.schedule_generator import generate_schedule, validate_schedule_inputs
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory
from rescue.tests.test_views import _member, _rescue_league, _run_stage

pytestmark = pytest.mark.django_db


def _sim_stage(tournament=None, **overrides):
    league = overrides.pop("league", None) or _rescue_league(tournament or TournamentFactory())
    return StageFactory(
        league=league,
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_SIMULATION,
        **overrides,
    )


def _url(name, tournament, league, **kwargs):
    return reverse(
        f"rescue:{name}",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, **kwargs},
    )


# ---------------------------------------------------------------------------
# Model validation: map required for Line/Maze, forbidden for Simulation
# ---------------------------------------------------------------------------


def test_map_clean_rejects_simulation_stage():
    stage = _sim_stage()
    map_ = RescueMap(stage=stage, name="M1")
    with pytest.raises(ValidationError):
        map_.full_clean()


def test_run_requires_map_for_line_stage():
    stage = _run_stage()  # default Line
    field = RescueFieldFactory(tournament=stage.league.tournament)
    run = RescueRun(stage=stage, field=field, map=None)
    with pytest.raises(ValidationError, match="Map is required"):
        run.full_clean(exclude=["field"])


def test_run_rejects_map_for_simulation_stage():
    """A RescueMap can never validly exist on a Simulation stage (RescueMap.
    clean() already rejects that), but RescueRun.clean() must independently
    reject one too, in case a map row ends up on a simulation stage some
    other way (e.g. a stage_type change after the map was created) --
    force the row directly via .objects.create() to bypass RescueMap's own
    clean() and isolate RescueRun's check."""
    stage = _sim_stage()
    field = RescueFieldFactory(tournament=stage.league.tournament)
    map_ = RescueMap.objects.create(stage=stage, name="M1")
    run = RescueRun(stage=stage, field=field, map=map_)
    with pytest.raises(ValidationError, match="no map"):
        run.full_clean(exclude=["field"])


def test_simulation_run_without_map_saves():
    stage = _sim_stage()
    field = RescueFieldFactory(tournament=stage.league.tournament)
    team = TeamFactory(league=stage.league)
    run = RescueRun(stage=stage, field=field, team=team, map=None, score=10, time_seconds=90)
    run.full_clean()
    run.save()
    assert run.pk is not None
    assert run.map_id is None


# ---------------------------------------------------------------------------
# schedule_generator: require_maps=False
# ---------------------------------------------------------------------------


def test_validate_schedule_inputs_allows_no_maps_when_not_required():
    validate_schedule_inputs(
        teams=["A", "B"], rounds=["R1", "R2"], fields=["F1"], maps=[], days=2, require_maps=False
    )  # must not raise


def test_generate_schedule_without_maps_leaves_map_name_blank():
    runs = generate_schedule(
        teams=["A", "B", "C", "D"],
        rounds=["R1", "R2", "R3", "R4"],
        fields=["F1", "F2"],
        maps=[],
        days=2,
        slot_minutes=12,
        small_break_multiplier=3,
        lunch_minutes=90,
        start_time=datetime(2026, 7, 17, 9, 0),
        require_maps=False,
    )
    assert len(runs) == 16
    assert all(r.map_name == "" for r in runs)


# ---------------------------------------------------------------------------
# Map-only views 404 for a Simulation stage
# ---------------------------------------------------------------------------


def test_maps_list_view_404s_for_simulation_stage(client):
    stage = _sim_stage()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.EDITOR))
    resp = client.get(_url("stage_maps", stage.league.tournament, stage.league, pk=stage.pk))
    assert resp.status_code == 404


def test_map_editor_view_404s_for_simulation_stage(client):
    stage = _sim_stage()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.EDITOR))
    resp = client.get(
        reverse(
            "rescue:stage_map_editor",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
                "map_pk": 1,
            },
        )
    )
    assert resp.status_code == 404


def test_maps_pdf_view_404s_for_simulation_stage(client):
    stage = _sim_stage()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.EDITOR))
    resp = client.get(
        reverse(
            "rescue:stage_maps_pdf",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Stage hub: Simulation is a run stage but shows no Maps card
# ---------------------------------------------------------------------------


def test_stage_hub_simulation_has_schedule_runs_ranking_but_no_maps_card(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(
        reverse(
            "rescue:stage",
            kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )
    )
    assert resp.status_code == 200
    assert b"Schedule" in resp.content
    assert b"Run overview" not in resp.content  # sanity: not the runs page itself
    assert b">Maps<" not in resp.content


def test_landing_page_offers_no_maps_link_for_simulation_stage(client):
    """The Rescue landing page's per-stage pills gate Maps on the stage
    actually owning maps. Gating them on "is a run stage" instead put a
    dead link to a 404 on every Simulation stage."""
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(reverse("rescue:landing", kwargs={"slug": tournament.slug}))
    assert resp.status_code == 200
    maps_url = _url("stage_maps", tournament, stage.league, pk=stage.pk)
    runs_url = _url("stage_runs", tournament, stage.league, pk=stage.pk)
    assert runs_url.encode() in resp.content
    assert maps_url.encode() not in resp.content


# ---------------------------------------------------------------------------
# Schedule generator/CSV/execute end-to-end for Simulation (no maps)
# ---------------------------------------------------------------------------


def test_generator_creates_simulation_runs_without_selecting_maps(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    teams = [TeamFactory(league=stage.league, name=f"Team{i}") for i in range(4)]
    rounds = [RescueRoundFactory(tournament=tournament, name=f"R{i}") for i in range(4)]
    fields = [RescueFieldFactory(tournament=tournament, name=f"F{i}") for i in range(2)]
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    schedule_url = _url("stage_schedule", tournament, stage.league, pk=stage.pk)
    resp = client.post(
        schedule_url,
        {
            "action": "generate",
            "teams": [t.pk for t in teams],
            "rounds": [r.pk for r in rounds],
            "fields_": [f.pk for f in fields],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert resp.status_code in (302, 303), resp.content
    assert RescueRun.objects.filter(stage=stage).count() == 0

    resp = client.post(schedule_url, {"action": "execute"})
    assert resp.status_code in (302, 303)
    runs = list(RescueRun.objects.filter(stage=stage))
    assert len(runs) == 16
    assert all(r.map_id is None for r in runs)


def test_csv_import_without_map_column_creates_simulation_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    team = TeamFactory(league=stage.league, name="Team0")
    round_ = RescueRoundFactory(tournament=tournament, name="R1")
    field = RescueFieldFactory(tournament=tournament, name="F1")
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    csv_content = (
        "Round,Team,Field,StartTime,NormalizationGroupId\n"
        f"{round_.name},{team.name},{field.name},2026-07-17T09:00,1\n"
    ).encode()
    upload = io.BytesIO(csv_content)
    upload.name = "schedule.csv"

    schedule_url = _url("stage_schedule", tournament, stage.league, pk=stage.pk)
    resp = client.post(schedule_url, {"action": "import_csv", "file": upload})
    assert resp.status_code in (302, 303), resp.content

    resp = client.post(schedule_url, {"action": "execute"})
    assert resp.status_code in (302, 303)
    run = RescueRun.objects.get(stage=stage)
    assert run.team == team
    assert run.field == field
    assert run.map_id is None


def test_csv_import_missing_map_column_still_required_for_line_stage(client):
    """The Map column stays mandatory for a Line/Maze stage even though it
    is now optional for Simulation -- confirms the two paths didn't get
    conflated."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    upload = io.BytesIO(
        b"Round,Team,Field,StartTime,NormalizationGroupId\nR1,TeamA,F1,2026-07-17T09:00,1\n"
    )
    upload.name = "bad.csv"
    resp = client.post(
        _url("stage_schedule", tournament, stage.league, pk=stage.pk),
        {"action": "import_csv", "file": upload},
    )
    assert resp.status_code == 200
    assert b"must have columns" in resp.content


# ---------------------------------------------------------------------------
# Run overview / edit render correctly for Simulation (no Map field/column)
# ---------------------------------------------------------------------------


def test_run_overview_hides_map_column_for_simulation(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    team = TeamFactory(league=stage.league, name="Alpha")
    RescueRun.objects.create(stage=stage, field=field, team=team, score=5, time_seconds=30)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_url("stage_runs", tournament, stage.league, pk=stage.pk))
    assert resp.status_code == 200
    assert b"<th>Map</th>" not in resp.content
    assert b"Alpha" in resp.content


def test_run_edit_form_has_no_map_field_for_simulation(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    team = TeamFactory(league=stage.league)
    run = RescueRun.objects.create(stage=stage, field=field, team=team, score=5, time_seconds=30)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(
        reverse(
            "rescue:stage_run_edit",
            kwargs={
                "slug": tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
                "run_pk": run.pk,
            },
        )
    )
    assert resp.status_code == 200
    assert b'name="map"' not in resp.content


def test_run_edit_updates_simulation_run_without_map(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    team = TeamFactory(league=stage.league)
    run = RescueRun.objects.create(stage=stage, field=field, team=team, score=5, time_seconds=30)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.post(
        reverse(
            "rescue:stage_run_edit",
            kwargs={
                "slug": tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
                "run_pk": run.pk,
            },
        ),
        {
            "field": field.pk,
            "score": 42,
            "time_seconds": 60,
            "status": RescueRun.Status.SCORED,
            "adjustment": 0,
            "version": run_version(run),
        },
    )
    assert resp.status_code in (302, 303), resp.content
    run.refresh_from_db()
    assert run.score == 42
    assert run.map_id is None


def _edit_url(tournament, stage, run):
    return reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def test_run_edit_score_on_unplayed_run_marks_it_scored(client):
    """A typed result must not leave the run PENDING, where rankings ignore it."""
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    run = RescueRun.objects.create(stage=stage, field=field, team=TeamFactory(league=stage.league))
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.post(
        _edit_url(tournament, stage, run),
        {
            "field": field.pk,
            "score": 42,
            "time_seconds": 60,
            "status": RescueRun.Status.PENDING,
            "adjustment": 0,
            "version": run_version(run),
        },
    )

    assert resp.status_code in (302, 303), resp.content
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


def test_run_edit_refuses_explicit_unplayed_status_with_a_result(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    run = RescueRun.objects.create(
        stage=stage,
        field=field,
        team=TeamFactory(league=stage.league),
        score=5,
        status=RescueRun.Status.SCORED,
    )
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.post(
        _edit_url(tournament, stage, run),
        {
            "field": field.pk,
            "score": 5,
            "time_seconds": 0,
            "status": RescueRun.Status.PENDING,
            "adjustment": 0,
            "version": run_version(run),
        },
    )

    assert resp.status_code == 200
    assert "status" in resp.context["form"].errors
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED


# ---------------------------------------------------------------------------
# Ranking works for a Simulation run stage (RUN_STAGE_TYPES already generic)
# ---------------------------------------------------------------------------


def test_ranking_view_computes_standings_for_simulation_stage(client):
    tournament = TournamentFactory(is_public=False)
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    team = TeamFactory(league=stage.league, name="Alpha")
    RescueRun.objects.create(
        stage=stage,
        field=field,
        team=team,
        score=50,
        time_seconds=90,
        normalization_group="G",
        status=RescueRun.Status.SCORED,
    )
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_url("stage_ranking", tournament, stage.league, pk=stage.pk))
    assert resp.status_code == 200
    assert b"Alpha" in resp.content
