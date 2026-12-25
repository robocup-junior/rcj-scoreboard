"""Regression tests for Rescue Simulation stage wiring: maps/runs/schedule/
ranking now work for Simulation exactly like Line/Maze, minus the map
concept the source CMS never had for Simulation
(``models/simRun.js`` carries no ``map`` field).

Companion to ``rescue/tests/test_models.py`` (map/run model validation),
``rescue/tests/test_schedule_generator.py`` (pure generator function), and
``rescue/tests/test_views_*.py`` (map/schedule/run views) -- this file covers
the specific Simulation cross-cuts those files' Line/Maze-focused fixtures
don't exercise.
"""

import pytest
from django.core.exceptions import ValidationError

from core.concurrency import token_for
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.constants import RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import RescueFieldFactory
from rescue.tests.views_helpers import _run_stage
from tests.helpers import make_caller, url
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_tournament():
    return TournamentFactory(is_public=False)


world = module_world(build_tournament)  # an empty tournament, built once for the module


def _sim_stage(tournament=None, **overrides):
    return _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_SIMULATION, **overrides)


# ---------------------------------------------------------------------------
# Model validation: map required for Line/Maze, forbidden for Simulation
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Map-only views 404 for a Simulation stage
# ---------------------------------------------------------------------------


@pytest.mark.sweep
@pytest.mark.parametrize("route", ["stage_maps", "stage_maps_pdf"])
def test_maps_list_view_404s_for_simulation_stage(client, route):
    stage = _sim_stage()
    client.force_login(make_caller("rescue.committee", stage.league.tournament))
    resp = client.get(url(f"rescue:{route}", stage))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Run overview / edit render correctly for Simulation (no Map field/column)
# ---------------------------------------------------------------------------


def _edit_as_pending(client, tournament, score, time_seconds, /, **stored):
    """The run edit form posted with a result and the status Pending, for a run stored as given."""
    stage = _sim_stage(tournament)
    field = RescueFieldFactory(tournament=tournament)
    run = RescueRun.objects.create(
        stage=stage, field=field, team=TeamFactory(league=stage.league), **stored
    )
    client.force_login(make_caller("rescue.committee", tournament))
    resp = client.post(
        url("rescue:stage_run_edit", run),
        {
            "field": field.pk,
            "score": score,
            "time_seconds": time_seconds,
            "status": RescueRun.Status.PENDING,
            "adjustment": 0,
            "version": token_for(run),
        },
    )
    run.refresh_from_db()
    return resp, run


def test_run_edit_score_on_unplayed_run_marks_it_scored(client, world):
    """A typed result must not leave the run PENDING, where rankings ignore it."""
    resp, run = _edit_as_pending(client, world, 42, 60)
    assert resp.status_code in (302, 303), resp.content
    assert run.status == RescueRun.Status.SCORED
    assert run.score == 42 and run.map_id is None


def test_run_edit_refuses_explicit_unplayed_status_with_a_result(client, world):
    resp, run = _edit_as_pending(client, world, 5, 0, score=5, status=RescueRun.Status.SCORED)
    assert resp.status_code == 400
    assert "status" in resp.context["form"].errors
    assert run.status == RescueRun.Status.SCORED
