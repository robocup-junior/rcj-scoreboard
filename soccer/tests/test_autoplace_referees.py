"""Auto-place only hands a match to referees who may and can take it.

Each rule is checked end to end through ``autoplace_stage``: availability (one window
must hold the whole match), league eligibility, ``active``, team conflicts, no double
booking across fields, and the ``referees_per_match`` setting.
"""

import contextlib
import datetime
import itertools
import zoneinfo

import pytest
from django.db import transaction

from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import LeagueScheduleOverrides, MatchReferee, SoccerStageConfig
from soccer.schedule import autoplace as scheduling
from soccer.schedule.timing import effective_match_duration, referees_per_match_for
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    PersonAvailabilityFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@contextlib.contextmanager
def _undone():
    """Run one variant of a scenario, then roll its writes back so the next starts clean."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


def _assigned(match):
    return list(
        MatchReferee.objects.filter(match=match).order_by("pk").values_list("referee", flat=True)
    )


def _inactive(ref, match):
    ref.active = False
    ref.save()


def _other_league_only(ref, match):
    ref.league_eligibilities.all().delete()
    RefereeLeagueEligibilityFactory(
        referee=ref, league=LeagueFactory(tournament=match.stage.league.tournament)
    )


def _no_window(ref, match):
    ref.person.availability.all().delete()


def _window_ends_mid_match(ref, match):
    tournament = match.stage.league.tournament
    ref.person.availability.all().delete()
    PersonAvailabilityFactory(
        referee=ref, starts_at=at(tournament, 8), ends_at=at(tournament, 9, 20)
    )


def _two_adjacent_windows_neither_long_enough(ref, match):
    """09:00-09:20 and 09:20-09:40 cover a 25-minute match only together."""
    tournament = match.stage.league.tournament
    ref.person.availability.all().delete()
    for start, end in (
        (at(tournament, 9), at(tournament, 9, 20)),
        (at(tournament, 9, 20), at(tournament, 9, 40)),
    ):
        PersonAvailabilityFactory(referee=ref, starts_at=start, ends_at=end)


def _home_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)


def _away_conflict(ref, match):
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)


DISQUALIFIERS = [
    _inactive,
    _other_league_only,
    _no_window,
    _window_ends_mid_match,
    _two_adjacent_windows_neither_long_enough,
    _home_conflict,
    _away_conflict,
]


@pytest.mark.sweep
def test_only_a_referee_who_may_and_can_take_the_match_is_given_it(tournament, league, stage):
    """One world, every disqualifier as a variant rolled back afterwards."""
    open_field(tournament)
    # the highest experience makes the disqualified referee the first choice on equal workload.
    preferred = eligible_referee(league, experience_level=5)
    fallback = eligible_referee(league, experience_level=4)
    for disqualify in DISQUALIFIERS:
        with _undone():
            match = pending_match(stage)
            disqualify(preferred, match)

            report = scheduling.autoplace_stage(stage, n_referees_per_match=1)

            assert report.placed_count == 1, disqualify.__name__
            assert _assigned(match) == [fallback.pk], disqualify.__name__
    with _undone():
        # Nobody left: the match is still placed, reported as understaffed.
        match = pending_match(stage)
        _inactive(preferred, match)
        _inactive(fallback, match)

        report = scheduling.autoplace_stage(stage, n_referees_per_match=1)

        assert report.placed_count == 1 and report.unplaced == []
        assert [p.match for p in report.understaffed] == [match]
        assert not MatchReferee.objects.exists()
        match.refresh_from_db()
        assert match.scheduled_start is not None and match.field is not None


@pytest.mark.sweep
def test_a_referee_is_not_double_booked_and_needs_one_window_that_holds_the_match(
    tournament, league, stage
):
    slot_25(tournament)
    first_field = open_field(tournament)
    open_field(tournament)
    with _undone():
        ref = eligible_referee(league)
        teams = [TeamFactory(league=league) for _ in range(4)]
        first = pending_match(stage, home_team=teams[0], away_team=teams[1])
        second = pending_match(stage, home_team=teams[2], away_team=teams[3])

        assert scheduling.autoplace_stage(stage).placed_count == 2
        first.refresh_from_db()
        second.refresh_from_db()
        assert (first.scheduled_start, first.field) == (at(tournament, 9), first_field)
        # The free second field at 09:00 is no use: the only referee is busy until 09:25, but
        # switching tables between consecutive slots is fine.
        assert (second.scheduled_start, second.field) == (at(tournament, 9, 25), first_field)
        assert _assigned(first) == _assigned(second) == [ref.pk]
    with _undone():
        # 09:00-09:15 cannot hold the match; the adjacent 09:15-10:00 window can (next grid
        # point 09:25).
        ref = eligible_referee(league, starts_at=at(tournament, 9), ends_at=at(tournament, 9, 15))
        PersonAvailabilityFactory(
            referee=ref, starts_at=at(tournament, 9, 15), ends_at=at(tournament, 10)
        )
        match = pending_match(stage)

        assert scheduling.autoplace_stage(stage).placed_count == 1
        match.refresh_from_db()
        assert match.scheduled_start == at(tournament, 9, 25)
        assert _assigned(match) == [ref.pk]


def test_the_number_of_referees_per_match(tournament, league, stage):
    """The schedule settings set it (0 ignores referee availability), a stage overrides it, too
    few referees place the match understaffed, and a value outside 0 to 5 is refused."""
    template = tournament.schedule_template
    open_field(tournament)
    with _undone():
        template.referees_per_match = 5
        template.save()
        for level in (0, 1, 2, 3, 4, 5):
            eligible_referee(league, experience_level=level)
        match = pending_match(stage)

        assert scheduling.autoplace_stage(stage).placed_count == 1  # n comes from the template
        roles = (
            MatchReferee.objects.filter(match=match).order_by("pk").values_list("role", flat=True)
        )
        assert list(roles) == ["main", "assistant", "assistant", "assistant", "assistant"]
    with _undone():
        template.referees_per_match = 3
        template.save()
        eligible_referee(league)
        eligible_referee(league)
        match = pending_match(stage)

        report = scheduling.autoplace_stage(stage)

        assert report.unplaced == []
        [placement] = report.understaffed
        assert (len(placement.assignments), placement.required) == (2, 3)
        assert MatchReferee.objects.filter(match=match).count() == 2
    with _undone():
        template.referees_per_match = 0
        template.save()
        eligible_referee(league, starts_at=at(tournament, 11), ends_at=at(tournament, 12))
        match = pending_match(stage)

        assert scheduling.autoplace_stage(stage).placed_count == 1
        match.refresh_from_db()
        assert match.scheduled_start == at(tournament, 9)
        assert not MatchReferee.objects.exists()
    with _undone():
        template.referees_per_match = 2
        template.save()
        assert referees_per_match_for(stage) == (2, "tournament")
        SoccerStageConfig.objects.update_or_create(stage=stage, defaults={"rr_legs": 1})
        with unlogged_writes("test data: the stage asks for no referees"):
            SoccerStageConfig.objects.filter(stage=stage).update(referees_per_match=0)
        assert referees_per_match_for(stage) == (0, "stage")
        match = pending_match(stage)
        assert scheduling.predict_autoplace(stage).placed[0].assignments == []
        assert scheduling.autoplace_stage(stage).placed_count == 1  # no referees needed or booked
        assert not MatchReferee.objects.filter(match=match).exists()
    for n in (6, -1):
        with pytest.raises(ValueError, match="between 0 and 5"):
            scheduling.autoplace_stage(stage, n_referees_per_match=n)


@pytest.mark.sweep
def test_every_assignment_of_a_busy_day_respects_every_referee_rule(tournament, league, stage):
    """A full round robin on two fields with mixed referees: every row passes the
    model checks and no referee works two overlapping matches."""
    for _ in range(2):
        open_field(tournament, end=datetime.time(13))
    teams = [TeamFactory(league=league) for _ in range(4)]
    refs = [
        eligible_referee(league),
        eligible_referee(league, starts_at=at(tournament, 9), ends_at=at(tournament, 10, 30)),
        eligible_referee(league, starts_at=at(tournament, 10), ends_at=at(tournament, 13)),
        eligible_referee(league, starts_at=at(tournament, 9, 10), ends_at=at(tournament, 11)),
        eligible_referee(league, active=False),
    ]
    RefereeTeamConflictFactory(referee=refs[0], team=teams[0])
    RefereeTeamConflictFactory(referee=refs[2], team=teams[3])
    for home, away in itertools.combinations(range(4), 2):
        pending_match(stage, home_team=teams[home], away_team=teams[away])

    report = scheduling.autoplace_stage(stage, n_referees_per_match=2)

    assert report.placed_count > 0
    rows = list(MatchReferee.objects.filter(match__stage=stage).select_related("match"))
    assert len(rows) == sum(len(p.assignments) for p in report.placed)
    for row in rows:
        row.full_clean()
    assert refs[4].pk not in {row.referee_id for row in rows}
    by_referee = {}
    for row in rows:
        start = row.match.scheduled_start
        by_referee.setdefault(row.referee_id, []).append(
            (start, start + effective_match_duration(row.match))
        )
    for spans in by_referee.values():
        for (a_start, a_end), (b_start, b_end) in itertools.combinations(spans, 2):
            assert a_end <= b_start or b_end <= a_start


@pytest.mark.sweep
def test_windows_are_compared_in_the_tournament_time_zone_on_a_dst_day():
    """Berlin springs forward on 2027-03-28: 09:00 local is 07:00 UTC that day."""
    tz = zoneinfo.ZoneInfo("Europe/Berlin")
    tournament = TournamentFactory(
        timezone="Europe/Berlin",
        start_date=datetime.date(2027, 3, 27),
        end_date=datetime.date(2027, 3, 29),
    )
    # A 20-minute grid from 09:00 has a point at exactly 10:00 local.
    league = LeagueFactory(tournament=tournament)
    LeagueScheduleOverrides.objects.create(
        league=league, match_duration=datetime.timedelta(minutes=20)
    )
    stage = StageFactory(league=league)
    day = datetime.date(2027, 3, 28)
    field = FieldFactory(tournament=tournament)
    FieldAvailabilityFactory(
        field=field, date=day, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )

    def local(hour):
        return datetime.datetime.combine(day, datetime.time(hour), tzinfo=tz)

    # The field opens at 09:00 local (07:00 UTC); the referee only from 10:00 local.
    ref = eligible_referee(league, starts_at=local(10), ends_at=local(11))
    match = pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == local(10)
    assert match.scheduled_start.astimezone(datetime.UTC).hour == 8
    assert match.field == field
    assert _assigned(match) == [ref.pk]
