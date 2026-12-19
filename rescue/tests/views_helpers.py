"""URLs, users and stages shared by the Rescue view tests."""

from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.line_map_helpers import line_doc
from tests.helpers import give_permission

#: The typed judge page of a Simulation run (Line and Maze runs have the Start, Scoring and Review
#: pages of ``rescue.judge``).
JUDGE_URLS = {RESCUE_STAGE_TYPE_SIMULATION: "rescue:stage_run_judge_simulation"}


def _judge_url(stage, run):
    """The typed judge page of a Simulation run, the Start page of a Line or Maze run."""
    return reverse(
        JUDGE_URLS.get(stage.stage_type, "rescue:stage_run_judge_start"),
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _landing_url(tournament):
    return reverse("rescue:landing", kwargs={"slug": tournament.slug})


def _stage_url(tournament, league, stage):
    return reverse(
        "rescue:stage",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _stage_create_url(tournament, league):
    return reverse("rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})


def _maps_url(tournament, league, stage):
    return reverse(
        "rescue:stage_maps",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _map_editor_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_editor",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _map_export_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_export",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _map_import_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_import",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _runs_url(tournament, league, stage):
    return reverse(
        "rescue:stage_runs",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _run_edit_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _member(tournament, role):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role=role)
    return user


def _staff(tournament, role):
    user = UserFactory()
    give_permission(user, tournament, role)
    return user


def _rescue_league(tournament, **overrides):
    data = {
        "tournament": tournament,
        "league_type": League.Type.RESCUE,
        "abbrev": "RSC",
    }
    data.update(overrides)
    return LeagueFactory(**data)


def _run_stage(tournament=None, stage_type=RESCUE_STAGE_TYPE_LINE, **overrides):
    league = overrides.pop("league", None) or _rescue_league(tournament or TournamentFactory())
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type, **overrides
    )


def _line_map_document(**overrides):
    """A finished Line map document: a tile on each of two floors, with elements on them."""
    return {
        **map_format.read(
            {
                "format": map_format.FORMAT,
                "version": map_format.VERSION,
                "league": "line",
                "name": "CMS Final",
                "finished": True,
                "size": {"width": 5, "length": 6, "floors": 2},
                "start": {"x": 0, "y": 0, "z": 0},
                "victims": {"live": 3, "dead": 2},
                "types": list(seed_types("line").values()),
                "tile_set": {
                    "id": "line-2026",
                    "designs": {
                        "straight": {"image": "straight.png"},
                        "corner": {
                            "image": "corner.png",
                            "links": [
                                {"input": "in_gap", "count": 1},
                                {"input": "in_intersection", "count": 1},
                            ],
                        },
                    },
                },
                "tiles": [
                    {"x": 0, "y": 0, "z": 0, "design": "straight", "rotation": 90},
                    {"x": 1, "y": 0, "z": 1, "design": "corner", "rotation": 180},
                ],
                "elements": [
                    {
                        "id": "obstacle@0,0,0#0",
                        "type": "obstacle",
                        "tile": [0, 0, 0],
                        "attrs": {"count": 1},
                    },
                    {"id": "ramp@0,0,0#0", "type": "ramp", "tile": [0, 0, 0], "attrs": {}},
                    {
                        "id": "checkpoint@0,0,0#0",
                        "type": "checkpoint",
                        "tile": [0, 0, 0],
                        "attrs": {},
                    },
                    {
                        "id": "speedbump@1,0,1#0",
                        "type": "speedbump",
                        "tile": [1, 0, 1],
                        "attrs": {"count": 1},
                    },
                    {
                        "id": "zone_entrance@1,0,1#south",
                        "type": "zone_entrance",
                        "tile": [1, 0, 1],
                        "wall": "south",
                        "attrs": {},
                    },
                    {
                        "id": "zone_exit@1,0,1#south",
                        "type": "zone_exit",
                        "tile": [1, 0, 1],
                        "wall": "south",
                        "attrs": {},
                    },
                ],
            }
        ),
        **overrides,
    }


def _map_with_two_checkpoints():
    """5 tiles in a row on the route (positions 0-4), checkpoints at 1 and 4; the evacuation zone is
    one walled cell below the course (its door the north edge), entered from the first tile."""
    marks = {(1, 0): {"checkpoint": True}, (4, 0): {"checkpoint": True}}
    marks[0, 0] = {"zone_entrance": "south"}
    document = line_doc(
        ["t0* t1 t2 t3 t4", ". . . . .", ". . . . ."],
        marks,
        walls=[(1, 1, "west"), (0, 2, "north")],
        extra_designs={f"t{n}": {"paths": {"west": "east", "east": "west"}} for n in range(5)},
    )
    return {**document, "name": "CMS Final", "finished": True, "victims": {"live": 0, "dead": 0}}


def _edit_version(client, tournament, stage, run):
    """The version token the edit page hands out, as a browser would submit it."""
    resp = client.get(_run_edit_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    return resp.context["run_version"]


def _run_edit_data(run, version, **overrides):
    data = {
        "field": run.field_id,
        "map": run.map_id,
        "status": run.status,
        "score": run.score,
        "time_seconds": run.time_seconds,
        "adjustment": run.adjustment,
        "normalization_group": "",
        "comment": "",
        "version": version,
    }
    data.update(overrides)
    return data


def _error_messages(resp):
    return [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]


def _simulation_stage(tournament=None):
    tournament = tournament or TournamentFactory()
    league = _rescue_league(tournament)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )


def _simulation_run(stage, **overrides):
    """Simulation runs never carry a map (MAP_STAGE_TYPES is Line/Maze only)."""
    field = RescueFieldFactory(tournament=stage.league.tournament)
    return RescueRunFactory(stage=stage, map=None, field=field, **overrides)
