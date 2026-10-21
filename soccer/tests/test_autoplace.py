"""End-to-end tests for ``autoplace_stage`` / ``predict_autoplace``."""

import datetime

import pytest

from core.models import Stage, Tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
)
from soccer import scheduling
from soccer.models import Match, MatchReferee, ScheduleTemplate
from soccer.scheduling import UnplacedReason
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def field(tournament):
    return open_field(tournament)


@pytest.fixture
def ref(league):
    return eligible_referee(league)


def _starts(matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


def _disable_autoplace(stage):
    template = stage.league.tournament.schedule_template
    template.autoplace_enabled = False
    template.save()


def _set_bad_timezone(stage):
    Tournament.objects.filter(pk=stage.league.tournament_id).update(timezone="Not/A/Real_Zone")


def _drop_template(stage):
    ScheduleTemplate.objects.filter(tournament=stage.league.tournament).delete()


def _make_non_soccer(stage):
    Stage.objects.filter(pk=stage.pk).update(league_app="not_soccer")


@pytest.mark.parametrize("run", [scheduling.autoplace_stage, scheduling.predict_autoplace])
@pytest.mark.parametrize(
    "breakage, kwargs, message",
    [
        (None, {"n_referees_per_match": 0}, "n_referees_per_match must be >= 1"),
        (_make_non_soccer, {}, r"stage\.league_app must be"),
        (_disable_autoplace, {}, "autoplace_enabled is False"),
        (_set_bad_timezone, {}, "invalid timezone"),
        (_drop_template, {}, "no ScheduleTemplate"),
    ],
)
def test_invalid_inputs_raise(stage, run, breakage, kwargs, message):
    if breakage:
        breakage(stage)
    stage = Stage.objects.select_related("league__tournament").get(pk=stage.pk)
    with pytest.raises(ValueError, match=message):
        run(stage, **kwargs)


def test_unknown_mode_raises(stage):
    with pytest.raises(ValueError, match="mode must be"):
        scheduling.autoplace_stage(stage, mode="bogus")


def test_places_every_match_across_fields_and_rerun_is_a_no_op(tournament, league, stage):
    fields = [open_field(tournament), open_field(tournament)]
    for _ in range(2):
        eligible_referee(league)
    teams = [TeamFactory(league=league) for _ in range(3)]
    matches = [
        pending_match(stage, home_team=teams[h], away_team=teams[a])
        for h, a in [(0, 1), (0, 2), (1, 2)]
    ]

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == len(report.placed) == 3
    assert report.unplaced == []
    for m in matches:
        m.refresh_from_db()
        assert m.scheduled_start is not None
        assert m.field in fields
        assert MatchReferee.objects.filter(match=m).count() == 1
    before = _starts(matches)
    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 0
    assert _starts(matches) == before


def test_unresolved_teams_are_reported_then_placed_once_resolved(league, stage, field, ref):
    resolved = pending_match(stage)
    placeholder = pending_match(
        stage, home_team=TeamFactory(league=league), away_team=None, away_placeholder="Winner QF1"
    )

    report = scheduling.autoplace_stage(stage)

    assert [p.match for p in report.placed] == [resolved]
    [unplaced] = report.unplaced
    assert unplaced.match == placeholder
    assert unplaced.reason == UnplacedReason.TEAMS_NOT_RESOLVED
    assert unplaced.detail == {}

    resolved.refresh_from_db()
    first_slot = (resolved.scheduled_start, resolved.field_id)
    placeholder.away_team = TeamFactory(league=league)
    placeholder.away_placeholder = ""
    placeholder.save()

    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 1
    placeholder.refresh_from_db()
    resolved.refresh_from_db()
    assert placeholder.scheduled_start is not None
    assert (resolved.scheduled_start, resolved.field_id) == first_slot


def _no_field(tournament, league):
    pass


def _short_window(tournament, league):
    open_field(tournament, end=datetime.time(9, 10))


def _other_league_field(tournament, league):
    open_field(tournament).leagues.set([LeagueFactory(tournament=tournament)])


@pytest.mark.parametrize("field_setup", [_no_field, _short_window, _other_league_field])
def test_no_valid_slot(tournament, league, stage, ref, field_setup):
    field_setup(tournament, league)
    pending_match(stage)
    report = scheduling.autoplace_stage(stage)
    assert report.placed_count == 0
    [unplaced] = report.unplaced
    assert unplaced.reason == UnplacedReason.NO_VALID_SLOT
    assert unplaced.detail == {}


def test_sweeps_past_team_busy_in_another_stage(tournament, league, stage, field, ref):
    team = TeamFactory(league=league)
    scheduled_match(
        StageFactory(league=league), home_team=team, field=FieldFactory(tournament=tournament)
    )
    match = pending_match(stage, home_team=team)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)
    assert match.field == field


def test_reset_clears_and_replaces_scheduled_matches(tournament, stage, field, ref):
    match = scheduled_match(stage, field=field)
    MatchRefereeFactory(match=match, referee=ref)

    assert scheduling.autoplace_stage(stage, mode="reset").placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert match.field == field
    assert MatchReferee.objects.filter(match=match).count() == 1


def test_prefers_the_less_loaded_referee(tournament, league, stage, field):
    busy, idle = eligible_referee(league, last_name="A"), eligible_referee(league, last_name="B")
    prior = scheduled_match(
        StageFactory(league=league), start=at(tournament, 13), field=open_field(tournament)
    )
    MatchRefereeFactory(match=prior, referee=busy)
    match = pending_match(stage)

    scheduling.autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == idle


def test_referee_busy_in_another_stage_is_skipped(tournament, league, stage, field):
    busy, free = eligible_referee(league, last_name="A"), eligible_referee(league, last_name="B")
    other_stage = StageFactory(league=league)
    MatchRefereeFactory(match=scheduled_match(other_stage, field=field), referee=busy)
    # Equal load, so only the 09:00 double-booking can push "A" aside.
    later = scheduled_match(other_stage, start=at(tournament, 13), field=field)
    MatchRefereeFactory(match=later, referee=free)
    second_field = open_field(tournament)
    match = pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert (match.scheduled_start, match.field) == (at(tournament, 9), second_field)
    assert MatchReferee.objects.get(match=match).referee == free


def test_rerun_after_adding_a_referee_places_only_the_leftovers(tournament, league, stage, field):
    eligible_referee(league, starts_at=at(tournament, 9), ends_at=at(tournament, 9, 25))
    first, second = pending_match(stage), pending_match(stage)

    scheduling.autoplace_stage(stage)
    first.refresh_from_db()
    first_slot = (first.scheduled_start, first.field_id)
    assert first_slot[0] is not None
    assert _starts([second]) == [None]

    eligible_referee(league, starts_at=at(tournament, 9))
    scheduling.autoplace_stage(stage, mode="fill")
    first.refresh_from_db()
    assert (first.scheduled_start, first.field_id) == first_slot
    assert _starts([second]) != [None]
