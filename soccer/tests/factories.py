"""factory-boy factories for soccer models."""

import datetime

import factory

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    VenueFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)


class SoccerStageConfigFactory(factory.django.DjangoModelFactory):
    """Builds a ``SoccerStageConfig`` whose type-specific fields match
    the stage's ``stage_type``. Defaults: ``rr_legs=1`` for RR,
    ``swiss_rounds=3`` for Swiss, ``se_bracket_size=4`` for SE. Callers
    can override any field; if caller overrides to a non-soccer
    ``stage_type`` the DB CheckConstraint will refuse the insert."""

    class Meta:
        model = "soccer.SoccerStageConfig"

    stage = factory.SubFactory(StageFactory)

    @factory.lazy_attribute
    def rr_legs(self):
        return 1 if self.stage.stage_type == STAGE_TYPE_ROUND_ROBIN else None

    @factory.lazy_attribute
    def swiss_rounds(self):
        return 3 if self.stage.stage_type == STAGE_TYPE_SWISS else None

    @factory.lazy_attribute
    def se_bracket_size(self):
        return 4 if self.stage.stage_type == STAGE_TYPE_SINGLE_ELIM else None


class VenueAvailabilityFactory(factory.django.DjangoModelFactory):
    """Builds a ``VenueAvailability`` inside the venue's tournament
    window so tests that do not care about dates never accidentally
    trip the outside-range warning."""

    class Meta:
        model = "soccer.VenueAvailability"

    venue = factory.SubFactory(VenueFactory)
    date = factory.LazyAttribute(lambda o: o.venue.tournament.start_date)
    starts_at = datetime.time(9, 0)
    ends_at = datetime.time(12, 0)


class MatchFactory(factory.django.DjangoModelFactory):
    """Builds a valid ``scheduled`` Match.

    Defaults:
    - teams are pinned to the stage's league (matches the stage/team
      league invariant enforced elsewhere);
    - ``sequence`` is drawn from a factory-boy sequence shared across
      factory instances — callers that need an explicit code or to
      test the (stage, sequence) unique constraint should pass
      ``sequence=`` explicitly;
    - leaves result fields null so the row is a valid ``scheduled``
      match. Tests that need completed/forfeited states should drive
      the transition explicitly.
    """

    class Meta:
        model = "soccer.Match"

    stage = factory.SubFactory(StageFactory)
    sequence = factory.Sequence(lambda n: n + 1)
    home_team = factory.LazyAttribute(lambda o: TeamFactory(league=o.stage.league))
    away_team = factory.LazyAttribute(lambda o: TeamFactory(league=o.stage.league))
    status = Match.Status.SCHEDULED


class RefereeFactory(factory.django.DjangoModelFactory):
    """Builds a ``Referee`` scoped to a freshly-created tournament. Override
    ``tournament=`` to pin multiple referees to the same tournament."""

    class Meta:
        model = "soccer.Referee"

    tournament = factory.SubFactory(TournamentFactory)
    first_name = factory.Sequence(lambda n: f"Ref{n}")
    last_name = factory.Sequence(lambda n: f"Surname{n}")


class RefereeAvailabilityFactory(factory.django.DjangoModelFactory):
    """Builds a window inside the referee's tournament so factory-built
    rows don't trip the outside-range soft reject. Default window:
    09:00-12:00 in the tournament's timezone on ``start_date``.
    Callers that test the outside-range path should pass
    ``starts_at=`` and ``ends_at=`` explicitly."""

    class Meta:
        model = "soccer.RefereeAvailability"

    referee = factory.SubFactory(RefereeFactory)

    @factory.lazy_attribute
    def starts_at(self):
        import zoneinfo

        tz = zoneinfo.ZoneInfo(self.referee.tournament.timezone)
        return datetime.datetime.combine(
            self.referee.tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

    @factory.lazy_attribute
    def ends_at(self):
        return self.starts_at + datetime.timedelta(hours=3)


class RefereeLeagueEligibilityFactory(factory.django.DjangoModelFactory):
    """Creates an eligibility pointing at a fresh League that's pinned
    to the referee's tournament so the cross-tournament invariant in
    clean() passes by default."""

    class Meta:
        model = "soccer.RefereeLeagueEligibility"

    referee = factory.SubFactory(RefereeFactory)
    league = factory.LazyAttribute(lambda o: LeagueFactory(tournament=o.referee.tournament))


class RefereeTeamConflictFactory(factory.django.DjangoModelFactory):
    """Creates a conflict whose team lives in a fresh League in the
    referee's tournament so the cross-tournament invariant holds."""

    class Meta:
        model = "soccer.RefereeTeamConflict"

    referee = factory.SubFactory(RefereeFactory)
    team = factory.LazyAttribute(
        lambda o: TeamFactory(league=LeagueFactory(tournament=o.referee.tournament))
    )


class MatchRefereeFactory(factory.django.DjangoModelFactory):
    """Builds a ``MatchReferee`` that passes ``clean()`` by default.

    Wires the full dependency graph needed for the seven validation
    branches in :meth:`soccer.models.MatchReferee.clean` to succeed:

    1. A tournament → league → stage → scheduled, non-bye match with an
       explicit ``duration`` (25 minutes, the spec default).
    2. A referee pinned to that tournament.
    3. A :class:`RefereeAvailability` window straddling the match
       (``scheduled_start - 1h`` to ``scheduled_end + 1h``).
    4. A :class:`RefereeLeagueEligibility` row for the match's league.

    Callers that want to exercise a specific failure branch should
    override ``match=``, ``referee=``, or both — the
    dependency-creation side effects live inside the ``referee``
    lazy_attribute, so passing an explicit referee skips them.
    """

    class Meta:
        model = "soccer.MatchReferee"

    @factory.lazy_attribute
    def match(self):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        return MatchFactory(
            stage=stage,
            scheduled_start=start,
            duration=datetime.timedelta(minutes=25),
        )

    @factory.lazy_attribute
    def referee(self):
        m = self.match
        ref = RefereeFactory(tournament=m.stage.league.tournament)
        # Use ``is not None`` rather than truthiness — ``timedelta(0)``
        # is falsy, and silently promoting it to the 25-minute default
        # would produce a misleading availability window for zero-duration
        # match fixtures. Mirrors the fix in ``MatchReferee.clean``
        # (commit 7474713).
        eff_duration = m.duration if m.duration is not None else datetime.timedelta(minutes=25)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=m.scheduled_start - datetime.timedelta(hours=1),
            ends_at=m.scheduled_start + eff_duration + datetime.timedelta(hours=1),
        )
        RefereeLeagueEligibilityFactory(referee=ref, league=m.stage.league)
        return ref
