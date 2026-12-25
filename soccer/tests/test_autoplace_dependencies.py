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
from soccer.tests.calendar_moves_helpers import undone
from soccer.tests.scheduling_helpers import (
    MIN25,
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
    with_referees,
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


def _earlier_match_of_the_team(tournament, league, stage_type, expected):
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


def _floor_ignores_later_and_cancelled_matches(tournament, league):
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


def _swiss_round_after_the_whole_previous_round(tournament, league):
    stage = StageFactory(league=league, stage_type="swiss")
    a, b, c, d = (TeamFactory(league=league) for _ in range(4))
    first, second = _rounds(stage, 2)
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=a,
        away_team=b,
        field=FieldFactory(tournament=tournament),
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


def _seeded_stages(tournament, league):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    # The source stage's last match decides who plays the final: it ends at 11:25.
    scheduled_match(source, start=at(tournament, 11), field=FieldFactory(tournament=tournament))
    match = pending_match(final, sequence=1)
    assert scheduling.autoplace_stage(final).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11, 30)


def _round_robin_is_not_ordered_even_when_seeded(tournament, league):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    robin = StageFactory(league=league, stage_type="round_robin", order=2)
    SoccerStageConfig.objects.create(stage=robin, rr_legs=1, seed_source_stage=source)
    scheduled_match(source, start=at(tournament, 11), field=FieldFactory(tournament=tournament))
    match = pending_match(robin, sequence=1)

    assert scheduling.autoplace_stage(robin).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def _played_source_match_without_a_time_does_not_block(tournament, league):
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


@pytest.mark.sweep
def test_a_match_starts_after_what_it_depends_on(tournament, league, field, ref):
    """One world, each dependency rule as a variant rolled back afterwards: building the
    tournament, field and referee per rule would cost most of the time."""
    slot_25(tournament)
    variants = [
        # Paired from the earlier round: after the team's earlier match ends (10:55), on the
        # 25-minute grid (#385). A round-robin has no dependency: the earliest free slot.
        lambda: _earlier_match_of_the_team(tournament, league, "swiss", (11, 5)),
        lambda: _earlier_match_of_the_team(tournament, league, "round_robin", (9, 0)),
        lambda: _floor_ignores_later_and_cancelled_matches(tournament, league),
        lambda: _swiss_round_after_the_whole_previous_round(tournament, league),
        lambda: _seeded_stages(tournament, league),
        lambda: _round_robin_is_not_ordered_even_when_seeded(tournament, league),
        lambda: _played_source_match_without_a_time_does_not_block(tournament, league),
    ]
    for variant in variants:
        with undone():
            variant()


def test_a_match_waits_while_what_it_depends_on_has_no_time(tournament, league, field, ref):
    with undone():
        _swiss_waits(league)
    with undone():
        _a_swiss_round_picked_before_the_earlier_one_waits_for_it(league)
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


def _a_swiss_round_picked_before_the_earlier_one_waits_for_it(league):
    """The host picks the round to place; the rounds are planned ahead, without teams yet."""
    swiss = StageFactory(league=league, stage_type="swiss")
    planned = dict(home_team=None, away_team=None)
    first, second = (
        pending_match(swiss, sequence=round_.index, stage_round=round_, **planned)
        for round_ in _rounds(swiss, 2)
    )
    report = scheduling.autoplace_stage(swiss, round_index=2)
    assert _waits(report)[second.pk].detail["message"] == "waits for round 1 to be scheduled"
    for index in (1, 2):
        assert scheduling.autoplace_stage(swiss, round_index=index).placed_count == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.scheduled_start < second.scheduled_start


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


@pytest.mark.sweep
def test_knockout_feeders_are_placed_before_the_final(tournament, league, field, ref):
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

    # A timed final: the automatic feeders must finish before it, the rest cannot fit.
    with undone():
        with unlogged_writes("test data: moved matches"):
            Match.objects.filter(stage=stage).update(scheduled_start=None, field=None)
        stage2 = StageFactory(league=league, stage_type="single_elim")
        SoccerStageConfig.objects.create(stage=stage2, se_bracket_size=4, third_place_match=False)
        first, second, final = plan_single_elim(stage2)
        final.scheduled_start, final.field = at(tournament, 9, 25), field
        final.save(update_fields=["scheduled_start", "field"])
        saved = (final.scheduled_start, final.field_id, final.version)

        report = scheduling.autoplace_stage(with_referees(stage2, 0))

        assert [p.match for p in report.placed] == [first]
        assert report.placed[0].start == at(tournament, 9)
        assert [(u.match, u.reason) for u in report.unplaced] == [
            (second, UnplacedReason.NO_VALID_SLOT)
        ]
        final.refresh_from_db()
        assert (final.scheduled_start, final.field_id, final.version) == saved
        second.refresh_from_db()
        assert second.scheduled_start is None and second.field_id is None


def _saved_dependents_bound_only_result_ordered_relationships(tournament, league, field, relation):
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
        report = run(with_referees(stage, 0))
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


def _inactive_saved_dependent_does_not_bound_its_feeder(tournament, league, field, status):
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

    [placement] = scheduling.autoplace_stage(with_referees(stage, 0)).placed

    assert placement.match == match and placement.start == at(tournament, 9)


def _referee_retry_keeps_the_feeder_before_its_saved_final(tournament, league, field):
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

    [placement] = scheduling.autoplace_stage(with_referees(stage, 1)).placed

    assert placement.match == feeder and placement.start == at(tournament, 9)
    assert placement.understaffed and placement.assignments == []


@pytest.mark.sweep
def test_saved_dependents_bound_their_feeders_only_when_result_ordered(tournament, league):
    slot_25(tournament)
    field = open_field(tournament)
    variants = [
        lambda relation=relation: _saved_dependents_bound_only_result_ordered_relationships(
            tournament, league, field, relation
        )
        for relation in ("swiss", "source", "round_robin")
    ] + [
        lambda: _inactive_saved_dependent_does_not_bound_its_feeder(
            tournament, league, field, Match.Status.WITHDRAWN_FORFEIT
        ),
        lambda: _inactive_saved_dependent_does_not_bound_its_feeder(
            tournament, league, field, Match.Status.CANCELLED
        ),
        lambda: _referee_retry_keeps_the_feeder_before_its_saved_final(tournament, league, field),
    ]
    for variant in variants:
        with undone():
            variant()
