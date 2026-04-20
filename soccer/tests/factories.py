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
