"""End-to-end tests for ``autoplace_stage`` / ``predict_autoplace``."""

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from core.models import StageRound
from core.tests.factories import (
    StageFactory,
)
from soccer.models import MatchReferee
from soccer.referees.assignments import assign_referee
from soccer.schedule import autoplace as scheduling
from soccer.tests.autoplace_helpers import field as field
from soccer.tests.autoplace_helpers import no_rest as no_rest
from soccer.tests.autoplace_helpers import ref as ref
from soccer.tests.scheduling_helpers import (
    MIN25,
    at,
    eligible_referee,
    open_field,
    pending_match,
    slot_25,
)

pytestmark = pytest.mark.django_db


def test_pending_swiss_rows_keep_preassigned_referees_and_reserve_their_time(tournament, league):
    slot_25(tournament)
    for _ in range(2):
        open_field(tournament)
    ref = eligible_referee(league)
    stage = StageFactory(league=league, stage_type="swiss")
    round_ = StageRound.objects.create(stage=stage, index=2)
    matches = [
        pending_match(stage, sequence=i, stage_round=round_, home_team=None, away_team=None)
        for i in (1, 2)
    ]
    kept = assign_referee(matches[0], ref, role=MatchReferee.Role.ASSISTANT)
    audit = LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(MatchReferee))
    before = audit.count()

    report = scheduling.autoplace_stage(stage)

    assert report.unplaced == []
    first, second = report.placed
    assert first.assignments == [(ref, MatchReferee.Role.ASSISTANT)]
    assert second.assignments == [(ref, MatchReferee.Role.MAIN)]
    assert first.start == at(tournament, 9)
    assert second.start == first.start + MIN25  # the other field cannot reuse this referee
    assert report.referee_loads == [(str(ref), 2)]
    kept.refresh_from_db()
    assert kept.role == MatchReferee.Role.ASSISTANT and kept.pinned
    assert kept.hours_covered is True  # so a later cut of their hours raises a to-do
    assert MatchReferee.objects.filter(match=matches[0]).count() == 1
    assert audit.count() == before + 1  # only the new second-row assignment is created
    assert MatchReferee.objects.get(match=matches[1]).role == MatchReferee.Role.MAIN
