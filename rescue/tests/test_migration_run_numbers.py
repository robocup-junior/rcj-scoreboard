"""``rescue.0003``: Rescue runs that exist before the release get tournament numbers after the
ones already handed out and stage codes that skip a code the tournament already uses; new runs
continue from there, and the migration goes back.

It runs with rows on PostgreSQL in real transactions (``transaction=True``), so the backfill and
the ``SET NOT NULL`` that follow it in the same migration meet as they do on a deploy."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.models import RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from soccer.models import ScheduleTemplate
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0002_map_builder_tiles_element_types_layouts")]


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


def _rescue_stage(league, order):
    return StageFactory(
        league=league, order=order, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )


def test_existing_runs_are_numbered_and_coded_new_runs_continue_and_the_migrations_reverse():
    latest = [("rescue", MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")[0][1])]
    tournament, other = TournamentFactory(), TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    first_stage, second_stage = _rescue_stage(league, 1), _rescue_stage(league, 2)
    other_stage = _rescue_stage(
        LeagueFactory(tournament=other, abbrev="RL", league_type="rescue"), 1
    )
    # A soccer match already holds number 7 and the code the first run would get.
    match = MatchFactory(
        stage=StageFactory(league=LeagueFactory(tournament=tournament)), number=7, code="RL#1:01"
    )
    assert (match.number, match.code) == (7, "RL#1:01")
    for t, last in ((tournament, 20), (other, 0)):
        ScheduleTemplate.objects.get_or_create(tournament=t)
        ScheduleTemplate.objects.filter(tournament=t).update(last_match_number=last)
    field, other_field = (
        RescueFieldFactory(tournament=tournament),
        RescueFieldFactory(tournament=other),
    )
    try:
        old = migrate(BEFORE)
        OldRun = old.get_model("rescue", "RescueRun")
        runs = [
            OldRun.objects.create(stage_id=stage.pk, field_id=field.pk)
            for stage in (first_stage, second_stage, first_stage)
        ]
        other_run = OldRun.objects.create(stage_id=other_stage.pk, field_id=other_field.pk)

        migrate(latest)
        got = {r.pk: (r.tournament_id, r.number, r.code) for r in RescueRun.objects.all()}
        assert [got[r.pk] for r in runs] == [
            (tournament.pk, 21, "RL#1:02"),
            (tournament.pk, 22, "RL#2:01"),
            (tournament.pk, 23, "RL#1:03"),
        ]
        assert got[other_run.pk] == (other.pk, 1, "RL#1:01")
        assert ScheduleTemplate.objects.get(tournament=tournament).last_match_number == 23
        entry = LogEntry.objects.get(
            additional_data__migration="rescue.0003_run_numbers", object_id=tournament.pk
        )
        assert entry.additional_data["tournament_id"] == tournament.pk

        new = RescueRunFactory(stage=first_stage, field=field)
        assert (new.number, new.code) == (24, "RL#1:04")

        back = migrate(BEFORE)  # the columns go, the runs stay
        assert back.get_model("rescue", "RescueRun").objects.count() == 5
    finally:
        migrate(latest)
