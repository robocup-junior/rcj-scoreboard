"""Table order in auto-place (#377 part A)."""

import pytest

from core.tests.factories import FieldFactory, StageFactory
from soccer.models import FieldAvailability
from soccer.schedule import autoplace as scheduling
from soccer.schedule.occupancy import _build_preload
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import eligible_referee, pending_match

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_autoplace_tries_table_2_before_table_10(league):
    tournament = league.tournament
    # Text order would put "Table 10" first.
    for name in ("Table 10", "Table 2"):
        field = FieldFactory(tournament=tournament, name=name, short_name=name[-2:].strip())
        FieldAvailabilityFactory(
            field=field, date=tournament.start_date, starts_at="09:00", ends_at="17:00"
        )
    stage = StageFactory(league=league, stage_type="round_robin")
    eligible_referee(league)
    match = pending_match(stage)
    state = _build_preload(stage)
    assert [f.name for f, _windows in state.eligible_fields] == ["Table 2", "Table 10"]
    scheduling.autoplace_stage(stage)
    match.refresh_from_db()
    assert match.field.name == "Table 2"
    assert FieldAvailability.objects.count() == 2
