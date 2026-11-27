"""Autoplace tests for match, round and stage dependencies."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.models import StageRound
from core.tests.factories import FieldFactory, StageFactory, TeamFactory, UserFactory
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import Match, SoccerStageConfig
from soccer.schedule import autoplace as scheduling
from soccer.schedule.changes import ScheduleChangeError, resolve_match
from soccer.schedule.report import UnplacedReason
from soccer.tests.autoplace_helpers import field as field
from soccer.tests.autoplace_helpers import no_rest as no_rest
from soccer.tests.autoplace_helpers import ref as ref
from soccer.tests.scheduling_helpers import (
    MIN25,
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)

pytestmark = pytest.mark.django_db


def _rounds(stage, n):
    """StageRound rows 1..n for a Swiss stage (other stage types get ``None``)."""
    if stage.stage_type != "swiss":
        return [None] * n
    return [
        StageRound.objects.create(stage=stage, index=i, paired_at=timezone.now())
        for i in range(1, n + 1)
    ]


@pytest.mark.parametrize(
    "stage_type, expected",
    [
        # Paired from the earlier round / fed by the earlier match: after it ends (10:55), on the
        # 25-minute grid (#385).
        ("swiss", (11, 5)),
        ("single_elim", (11, 5)),
        # No dependency between round-robin matches: the earliest free slot, as before.
        ("round_robin", (9, 0)),
    ],
)
def test_dependent_match_starts_after_the_teams_earlier_match(
    tournament, league, field, ref, stage_type, expected
):
    slot_25(tournament)
    stage = StageFactory(league=league, stage_type=stage_type)
    team, other = TeamFactory(league=league), TeamFactory(league=league)
    rounds = _rounds(stage, 2)
    # The host put the earlier match at 10:30 by hand on another table; ``field`` is free.
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=team,
        field=FieldFactory(tournament=tournament),
        stage_round=rounds[0],
    )
    later = pending_match(stage, sequence=2, home_team=team, away_team=other, stage_round=rounds[1])

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed[0].start == at(tournament, *expected)
    later.refresh_from_db()
    assert later.scheduled_start == at(tournament, *expected)


def test_dependency_floor_ignores_later_and_cancelled_matches(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="swiss")
    team = TeamFactory(league=league)
    first, second, third = _rounds(stage, 3)
    other_field = FieldFactory(tournament=tournament)
    scheduled_match(
        stage,
        sequence=5,
        start=at(tournament, 11),
        home_team=team,
        field=other_field,
        stage_round=third,
    )
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=team,
        field=other_field,
        stage_round=first,
        status=Match.Status.CANCELLED,
    )
    match = pending_match(stage, sequence=2, home_team=team, stage_round=second)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def test_swiss_round_starts_after_the_whole_previous_round(tournament, league, field, ref):
    slot_25(tournament)
    stage = StageFactory(league=league, stage_type="swiss")
    a, b, c, d = (TeamFactory(league=league) for _ in range(4))
    first, second = _rounds(stage, 2)
    elsewhere = FieldFactory(tournament=tournament)
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=a,
        away_team=b,
        field=elsewhere,
        stage_round=first,
    )
    # The round's last match ends at 11:25 (grid: 11:30); round 2 is paired from its result too.
    scheduled_match(
        stage,
        sequence=2,
        start=at(tournament, 11),
        home_team=c,
        away_team=d,
        field=FieldFactory(tournament=tournament),
        stage_round=first,
    )
    match = pending_match(stage, sequence=3, home_team=a, away_team=b, stage_round=second)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11, 30)


def test_stage_seeded_from_another_starts_after_the_source_stage(tournament, league, field, ref):
    slot_25(tournament)
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    # The source stage's last match decides who plays the final: it ends at 11:25.
    scheduled_match(source, start=at(tournament, 11), field=FieldFactory(tournament=tournament))
    match = pending_match(final, sequence=1)

    assert scheduling.autoplace_stage(final).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11, 30)


def _waits(report):
    return {u.match.pk: u for u in report.unplaced if u.reason == UnplacedReason.WAITS_FOR_SCHEDULE}


def test_swiss_round_waits_while_an_earlier_round_is_unscheduled(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="swiss")
    a, b = TeamFactory(league=league), TeamFactory(league=league)
    first, second = _rounds(stage, 2)
    # Round 1 has a match too long for any window, so it cannot get a time this run.
    pending_match(
        stage,
        sequence=1,
        home_team=a,
        away_team=None,
        stage_round=first,
        duration=datetime.timedelta(hours=5),
    )
    later = pending_match(
        stage, sequence=2, home_team=b, away_team=TeamFactory(league=league), stage_round=second
    )

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed_count == 0
        assert _waits(report)[later.pk].detail["message"] == "waits for round 1 to be scheduled"
    later.refresh_from_db()
    assert later.scheduled_start is None


def test_knockout_match_waits_for_its_unscheduled_feeder(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="single_elim")
    team, other = TeamFactory(league=league), TeamFactory(league=league)
    feeder = pending_match(
        stage, sequence=1, home_team=team, away_team=None, duration=datetime.timedelta(hours=5)
    )
    final = pending_match(stage, sequence=2, home_team=team, away_team=other)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 0
    assert (
        _waits(report)[final.pk].detail["message"]
        == f"waits for match {feeder.code} to be scheduled"
    )


def test_seeded_stage_waits_for_an_unscheduled_source_stage(tournament, league, field, ref):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    pending_match(source, sequence=1)
    match = pending_match(final, sequence=1)

    report = scheduling.autoplace_stage(final)

    assert report.placed_count == 0
    assert (
        _waits(report)[match.pk].detail["message"]
        == f"waits for stage {source.name!r} to be scheduled"
    )


def test_round_robin_is_not_ordered_even_when_seeded(tournament, league, field, ref):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    robin = StageFactory(league=league, stage_type="round_robin", order=2)
    SoccerStageConfig.objects.create(stage=robin, rr_legs=1, seed_source_stage=source)
    scheduled_match(source, start=at(tournament, 11), field=FieldFactory(tournament=tournament))
    match = pending_match(robin, sequence=1)

    assert scheduling.autoplace_stage(robin).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def test_played_source_match_without_a_time_does_not_block_the_seeded_stage(
    tournament, league, field, ref
):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    pending_match(
        source,
        sequence=1,
        status=Match.Status.COMPLETED,
        home_goals=1,
        away_goals=0,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
    match = pending_match(final, sequence=1)

    assert scheduling.autoplace_stage(final).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start is not None


def test_pending_final_is_placed_after_its_semi_finals(tournament, league, field, ref):
    slot_25(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    sf1 = pending_match(stage, sequence=1, code=f"{league.abbrev}#1:SF1")
    sf2 = pending_match(stage, sequence=2, code=f"{league.abbrev}#1:SF2")
    final = pending_match(
        stage,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {sf1.code}",
        away_placeholder=f"Winner of {sf2.code}",
    )

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed_count == 3 and report.unplaced == []
    for match in (sf1, sf2, final):
        match.refresh_from_db()
    assert final.scheduled_start >= max(m.scheduled_start for m in (sf1, sf2)) + MIN25
    assert final.is_pairing_pending


@pytest.mark.parametrize("run", [scheduling.predict_autoplace, scheduling.autoplace_stage])
def test_automatic_feeders_finish_before_the_already_timed_final(tournament, league, run):
    slot_25(tournament)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4, third_place_match=False)
    first, second, final = plan_single_elim(stage)
    final.scheduled_start, final.field = at(tournament, 9, 25), field
    final.save(update_fields=["scheduled_start", "field"])
    saved = (final.scheduled_start, final.field_id, final.version)
    before = LogEntry.objects.count()

    report = run(stage, n_referees_per_match=0)

    assert [p.match for p in report.placed] == [first]
    assert report.placed[0].start == at(tournament, 9)
    assert [(u.match, u.reason) for u in report.unplaced] == [
        (second, UnplacedReason.NO_VALID_SLOT)
    ]
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved
    second.refresh_from_db()
    assert second.scheduled_start is None and second.field_id is None
    if run is scheduling.predict_autoplace:
        first.refresh_from_db()
        assert first.scheduled_start is None and LogEntry.objects.count() == before


def _eight_team_bracket_with_timed_final(tournament, league, start):
    slot_25(tournament)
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


@pytest.mark.parametrize("run", [scheduling.predict_autoplace, scheduling.autoplace_stage])
def test_quarterfinals_reserve_untimed_semifinals_before_saved_final(tournament, league, run):
    stage, matches, _field = _eight_team_bracket_with_timed_final(
        tournament, league, at(tournament, 9, 25)
    )
    final = matches[-1]
    saved = (final.scheduled_start, final.field_id, final.version)
    before = LogEntry.objects.count()

    report = run(stage)

    assert report.placed == []
    assert [u.reason for u in report.unplaced[:4]] == [UnplacedReason.NO_VALID_SLOT] * 4
    assert [u.reason for u in report.unplaced[4:]] == [UnplacedReason.WAITS_FOR_SCHEDULE] * 2
    assert all(Match.objects.get(pk=m.pk).scheduled_start is None for m in matches[:-1])
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved
    assert LogEntry.objects.count() == before


@pytest.mark.parametrize(
    "final_minute,earlier_slot_occupied,semifinal_minutes,can_fit",
    [(25, False, 25, False), (50, False, 25, True), (50, True, 25, False), (50, False, 50, False)],
)
def test_resolve_quarterfinal_leaves_time_for_untimed_semifinal(
    tournament, league, final_minute, earlier_slot_occupied, semifinal_minutes, can_fit
):
    _stage, matches, field = _eight_team_bracket_with_timed_final(
        tournament, league, at(tournament, 9, final_minute)
    )
    quarterfinal, final = matches[0], matches[-1]
    semifinal = next(
        m
        for m in matches
        if f"Winner of {quarterfinal.code}" in (m.home_placeholder, m.away_placeholder)
    )
    semifinal.duration = datetime.timedelta(minutes=semifinal_minutes)
    semifinal.save(update_fields=["duration"])
    if earlier_slot_occupied:
        scheduled_match(StageFactory(league=league), field=field)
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
    assert (final.scheduled_start, final.field_id, final.version) == saved


@pytest.mark.parametrize(
    "relation", ["swiss", "source", "resolved_knockout", "round_robin", "round_robin_receiver"]
)
def test_saved_dependents_bound_only_result_ordered_relationships(tournament, league, relation):
    slot_25(tournament)
    field = open_field(tournament)
    if relation == "swiss":
        stage = StageFactory(league=league, stage_type="swiss")
        first, second = _rounds(stage, 2)
        match = pending_match(stage, sequence=1, stage_round=first, home_team=None, away_team=None)
        dependent = scheduled_match(
            stage,
            sequence=2,
            stage_round=second,
            home_team=None,
            away_team=None,
            start=at(tournament, 9, 25),
            field=field,
        )
    elif relation in ("source", "round_robin_receiver"):
        stage = StageFactory(league=league, stage_type="round_robin", order=1)
        target = StageFactory(
            league=league,
            stage_type="single_elim" if relation == "source" else "round_robin",
            order=2,
        )
        kind = {"se_bracket_size": 2} if relation == "source" else {"rr_legs": 1}
        SoccerStageConfig.objects.create(stage=target, seed_source_stage=stage, **kind)
        match = pending_match(stage)
        dependent = scheduled_match(target, start=at(tournament, 9, 25), field=field)
    else:
        stage = StageFactory(
            league=league,
            stage_type="single_elim" if relation == "resolved_knockout" else "round_robin",
        )
        match = pending_match(stage, sequence=1)
        dependent = scheduled_match(
            stage,
            sequence=2,
            home_team=match.home_team,
            start=at(tournament, 9, 25),
            field=field,
        )
    scheduled_match(StageFactory(league=league), field=field)  # blocks the only earlier slot
    saved = (dependent.scheduled_start, dependent.field_id, dependent.version)

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage, n_referees_per_match=0)
        if relation.startswith("round_robin"):
            assert report.unplaced == []
            assert report.placed[0].start == at(tournament, 9, 50)
        else:
            assert report.placed == []
            assert [(u.match, u.reason) for u in report.unplaced] == [
                (match, UnplacedReason.NO_VALID_SLOT)
            ]
    dependent.refresh_from_db()
    assert (dependent.scheduled_start, dependent.field_id, dependent.version) == saved


@pytest.mark.parametrize("status", [Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
def test_inactive_saved_dependents_do_not_bound_feeders(tournament, league, status):
    slot_25(tournament)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    match = pending_match(stage, sequence=1)
    result = (
        {
            "home_goals": 0,
            "away_goals": 0,
            "home_points": 3,
            "away_points": 0,
            "reported_by": UserFactory(),
            "reported_at": timezone.now(),
        }
        if status == Match.Status.WITHDRAWN_FORFEIT
        else {}
    )
    scheduled_match(
        stage,
        sequence=2,
        status=status,
        field=field,
        home_placeholder=f"Winner of {match.code}",
        **result,
    )

    [placement] = scheduling.autoplace_stage(stage, n_referees_per_match=0).placed

    assert placement.match == match and placement.start == at(tournament, 9)


def test_referee_retry_keeps_the_feeder_before_its_saved_final(tournament, league):
    slot_25(tournament)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    feeder = pending_match(stage, sequence=1, home_team=None, away_team=None)
    scheduled_match(
        stage,
        sequence=2,
        field=field,
        start=at(tournament, 9, 25),
        home_placeholder=f"Winner of {feeder.code}",
    )
    eligible_referee(league, starts_at=at(tournament, 9, 50))

    [placement] = scheduling.autoplace_stage(stage).placed

    assert placement.match == feeder and placement.start == at(tournament, 9)
    assert placement.understaffed and placement.assignments == []


def test_pending_final_waits_while_a_feeder_has_no_time(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="single_elim")
    feeder = pending_match(
        stage,
        sequence=1,
        code=f"{league.abbrev}#1:SF1",
        duration=datetime.timedelta(hours=5),
    )
    final = pending_match(
        stage,
        sequence=2,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {feeder.code}",
        away_placeholder="",
    )

    report = scheduling.autoplace_stage(stage)

    assert (
        _waits(report)[final.pk].detail["message"]
        == f"waits for match {feeder.code} to be scheduled"
    )
