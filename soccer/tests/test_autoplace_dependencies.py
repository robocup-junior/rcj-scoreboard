"""Autoplace tests for match, round and stage dependencies."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.models import StageRound
from core.tests.factories import StageFactory, TeamFactory
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import Match, SoccerStageConfig
from soccer.schedule import autoplace as scheduling
from soccer.schedule.changes import ScheduleChangeError, resolve_match
from soccer.schedule.report import UnplacedReason
from soccer.tests.autoplace_helpers import field as field
from soccer.tests.autoplace_helpers import no_rest as no_rest
from soccer.tests.autoplace_helpers import ref as ref
from soccer.tests.calendar_moves_helpers import undone
from soccer.tests.scheduling_helpers import (
    at,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _rounds(stage, n):
    """StageRound rows 1..n for a Swiss stage (other stage types get ``None``)."""
    if stage.stage_type != "swiss":
        return [None] * n
    return [
        StageRound.objects.create(stage=stage, index=i, paired_at=timezone.now())
        for i in range(1, n + 1)
    ]


def _waits(report):
    return {u.match.pk: u for u in report.unplaced if u.reason == UnplacedReason.WAITS_FOR_SCHEDULE}


def test_a_match_waits_while_what_it_depends_on_has_no_time(tournament, league, field, ref):
    with undone():
        _swiss_waits(league)
    with undone():
        _knockout_waits(league)
    with undone():
        _seeded_waits(league)


def _swiss_waits(league):
    swiss = StageFactory(league=league, stage_type="swiss")
    first, second = _rounds(swiss, 2)
    # Round 1 has a match too long for any window, so it cannot get a time this run.
    pending_match(
        swiss,
        sequence=1,
        home_team=TeamFactory(league=league),
        away_team=None,
        stage_round=first,
        duration=datetime.timedelta(hours=5),
    )
    later = pending_match(
        swiss,
        sequence=2,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        stage_round=second,
    )
    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(swiss)
        assert report.placed_count == 0
        assert _waits(report)[later.pk].detail["message"] == "waits for round 1 to be scheduled"
    later.refresh_from_db()
    assert later.scheduled_start is None


def _knockout_waits(league):
    knockout = StageFactory(league=league, stage_type="single_elim")
    feeder = pending_match(
        knockout,
        sequence=1,
        code=f"{league.abbrev}#1:SF1",
        duration=datetime.timedelta(hours=5),
    )
    by_team = pending_match(knockout, sequence=2, home_team=feeder.home_team)
    by_placeholder = pending_match(
        knockout,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {feeder.code}",
        away_placeholder="",
    )
    report = scheduling.autoplace_stage(knockout)
    assert report.placed_count == 0
    for waiting in (by_team, by_placeholder):
        message = f"waits for match {feeder.code} to be scheduled"
        assert _waits(report)[waiting.pk].detail["message"] == message


def _seeded_waits(league):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    pending_match(source, sequence=1)
    match = pending_match(final, sequence=1)
    report = scheduling.autoplace_stage(final)
    assert report.placed_count == 0
    assert _waits(report)[match.pk].detail["message"] == (
        f"waits for stage {source.name!r} to be scheduled"
    )


def _eight_team_bracket_with_timed_final(tournament, league, start):
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=8, third_place_match=False)
    matches = plan_single_elim(stage)
    final = matches[-1]
    final.scheduled_start, final.field = start, field
    final.save(update_fields=["scheduled_start", "field"])
    return stage, matches, field


def test_quarterfinals_leave_time_for_untimed_semifinals_before_a_saved_final(tournament, league):
    slot_25(tournament)
    stage, matches, field = _eight_team_bracket_with_timed_final(
        tournament, league, at(tournament, 9, 25)
    )
    quarterfinal, final = matches[0], matches[-1]
    saved = (final.scheduled_start, final.field_id, final.version)
    before = LogEntry.objects.count()

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed == []
        assert [u.reason for u in report.unplaced[:4]] == [UnplacedReason.NO_VALID_SLOT] * 4
        assert [u.reason for u in report.unplaced[4:]] == [UnplacedReason.WAITS_FOR_SCHEDULE] * 2
        assert all(Match.objects.get(pk=m.pk).scheduled_start is None for m in matches[:-1])
        final.refresh_from_db()
        assert (final.scheduled_start, final.field_id, final.version) == saved
        assert LogEntry.objects.count() == before

    semifinal = next(
        m
        for m in matches
        if f"Winner of {quarterfinal.code}" in (m.home_placeholder, m.away_placeholder)
    )
    # (final minute, earlier slot occupied, semifinal minutes, quarterfinal can be resolved)
    for final_minute, occupied, semifinal_minutes, can_fit in [
        (25, False, 25, False),
        (50, False, 25, True),
        (50, True, 25, False),
        (50, False, 50, False),
    ]:
        with undone():
            with unlogged_writes("test data: moved matches"):
                Match.objects.filter(pk=final.pk).update(
                    scheduled_start=at(tournament, 9, final_minute)
                )
                Match.objects.filter(pk=semifinal.pk).update(
                    duration=datetime.timedelta(minutes=semifinal_minutes)
                )
            if occupied:
                scheduled_match(StageFactory(league=league), field=field)
            quarterfinal.refresh_from_db()
            final.refresh_from_db()
            saved = (final.scheduled_start, final.field_id, final.version)
            if can_fit:
                resolve_match(quarterfinal, version=quarterfinal.version)
                quarterfinal.refresh_from_db()
                assert quarterfinal.scheduled_start == at(tournament, 9)
            else:
                with pytest.raises(ScheduleChangeError, match="no valid slot"):
                    resolve_match(quarterfinal, version=quarterfinal.version)
                quarterfinal.refresh_from_db()
                assert quarterfinal.scheduled_start is None and quarterfinal.field_id is None
            final.refresh_from_db()
            assert (final.scheduled_start, final.field_id, final.version) == saved, (
                final_minute,
                occupied,
                semifinal_minutes,
            )
