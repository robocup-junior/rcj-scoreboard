"""rescue 0024 moves rounds from the tournament to the stage, and back."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0023_slot_minutes_help_text")]
AFTER = [("rescue", "0024_rounds_per_stage")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    core_leaf = executor.loader.graph.leaf_nodes("core")
    executor.migrate([*targets, *core_leaf])
    return executor.loader.project_state([*targets, *core_leaf]).apps


@pytest.fixture
def old_apps():
    yield _migrate(BEFORE)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


class World:
    """One tournament with a Line and a Maze stage, a Simulation stage and fields."""

    def __init__(self, apps):
        self.apps = apps
        tournament = apps.get_model("core", "Tournament").objects.create(
            name="T", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
        )
        self.tournament = tournament
        league = apps.get_model("core", "League").objects.create(
            tournament=tournament, name="Rescue", league_type="rescue", abbrev="RL", order=1
        )
        Stage = apps.get_model("core", "Stage")
        self.line, self.maze, self.sim = (
            Stage.objects.create(
                league=league, name=kind, order=n, league_app="rescue", stage_type=kind
            )
            for n, kind in enumerate(("line", "maze", "simulation"), 1)
        )
        self.field = apps.get_model("core", "Field").objects.create(
            tournament=tournament, group="rescue", name="F1", short_name="F1"
        )

    def round(self, name, minutes=12):
        return self.apps.get_model("rescue", "RescueRound").objects.create(
            tournament=self.tournament, name=name, slot_minutes=minutes
        )

    def run(self, stage, round_):
        return self.apps.get_model("rescue", "RescueRun").objects.create(
            stage=stage, round=round_, field=self.field
        )


def _rounds(stage_ids=None):
    from rescue.models import RescueRound

    rows = RescueRound.objects.values_list("stage__name", "name", "slot_minutes")
    return sorted(rows)


def _notes():
    return [
        e.additional_data["note"]
        for e in LogEntry.objects.filter(additional_data__migration="rescue.0024_rounds_per_stage")
    ]


def test_a_round_shared_by_two_stages_splits_and_merges_back(old_apps):
    w = World(old_apps)
    r1 = w.round("R1", 12)
    line_run, maze_run = w.run(w.line, r1), w.run(w.maze, r1)
    old_apps.get_model("rescue", "RescuePublishedRound").objects.create(stage=w.maze, round=r1)

    apps = _migrate(AFTER)
    Run = apps.get_model("rescue", "RescueRun")
    line_round = Run.objects.get(pk=line_run.pk).round
    maze_round = Run.objects.get(pk=maze_run.pk).round
    assert (line_round.pk, line_round.stage_id) == (r1.pk, w.line.pk)  # lowest stage keeps it
    assert maze_round.pk != r1.pk and maze_round.stage_id == w.maze.pk
    assert (maze_round.name, maze_round.slot_minutes) == ("R1", 12)
    published = apps.get_model("rescue", "RescuePublishedRound").objects.get()
    assert published.round_id == maze_round.pk
    assert any("1 copy made" in note for note in _notes())

    # A longer copy: going back merges by name and keeps the longest run length.
    apps.get_model("rescue", "RescueRound").objects.filter(pk=maze_round.pk).update(slot_minutes=20)
    back = _migrate(BEFORE)
    (merged,) = back.get_model("rescue", "RescueRound").objects.all()
    assert (merged.pk, merged.name, merged.slot_minutes) == (r1.pk, "R1", 20)
    assert merged.tournament_id == w.tournament.pk
    Run = back.get_model("rescue", "RescueRun")
    assert {Run.objects.get(pk=line_run.pk).round_id, Run.objects.get(pk=maze_run.pk).round_id} == {
        r1.pk
    }
    assert back.get_model("rescue", "RescuePublishedRound").objects.get().round_id == r1.pk
    assert any("run lengths differed for R1" in note for note in _notes())


def test_a_round_without_runs_is_copied_to_every_run_stage(old_apps):
    w = World(old_apps)
    w.round("R9", 15)
    # A tournament with no run stage: its unused round has nowhere to go.
    other = old_apps.get_model("core", "Tournament").objects.create(
        name="U", slug="u", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    old_apps.get_model("rescue", "RescueRound").objects.create(tournament=other, name="X")

    _migrate(AFTER)
    assert _rounds() == [("line", "R9", 15), ("maze", "R9", 15), ("simulation", "R9", 15)]
    notes = _notes()
    assert any("copied to 3 stage(s) each" in note for note in notes)
    assert any("deleted (no Rescue stage)" in note for note in notes)
