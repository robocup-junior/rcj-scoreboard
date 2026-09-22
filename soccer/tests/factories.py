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
    Inspection,
    LeagueInspectionProfile,
    Match,
    RefereeAvailability,
    RefereeLeagueEligibility,
    ScheduleTemplate,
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

    Resolves to a valid row regardless of whether the caller overrode
    ``match=``, ``referee=``, neither, or both. The dependency graph
    (availability window + league eligibility) is wired in
    :meth:`_create` AFTER the declarative attributes resolve, so the
    happy path is symmetric: overriding ``match=`` doesn't break
    the wiring, and neither does overriding ``referee=`` — closes the
    asymmetry that codex flagged across two review rounds.

    Tests exercising failure branches should either construct
    ``MatchReferee(match=..., referee=...)`` directly or pass an
    explicit pair whose deps violate the branch under test before the
    factory sees them (the ``_create`` hook is idempotent — it only
    creates the rows when a covering window or eligibility row does
    NOT already exist).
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
        return RefereeFactory(tournament=self.match.stage.league.tournament)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        match = kwargs.get("match")
        referee = kwargs.get("referee")
        if match is not None and referee is not None and match.scheduled_start is not None:
            # ``is not None`` rather than truthiness — ``timedelta(0)``
            # is falsy; mirrors the clean() fix (commit 7474713).
            eff_duration = (
                match.duration if match.duration is not None else datetime.timedelta(minutes=25)
            )
            match_end = match.scheduled_start + eff_duration
            # Idempotent: only create the dep rows when no covering
            # window / eligibility exists, so callers pre-seeding a
            # specific branch-failure shape aren't overwritten.
            if not RefereeAvailability.objects.filter(
                referee=referee,
                starts_at__lte=match.scheduled_start,
                ends_at__gte=match_end,
            ).exists():
                RefereeAvailabilityFactory(
                    referee=referee,
                    starts_at=match.scheduled_start - datetime.timedelta(hours=1),
                    ends_at=match_end + datetime.timedelta(hours=1),
                )
            if not RefereeLeagueEligibility.objects.filter(
                referee=referee, league_id=match.stage.league_id
            ).exists():
                RefereeLeagueEligibilityFactory(referee=referee, league=match.stage.league)
        return super()._create(model_class, *args, **kwargs)


class ScheduleTemplateFactory(factory.django.DjangoModelFactory):
    """Returns the template the Tournament post_save signal already made."""

    class Meta:
        model = ScheduleTemplate
        django_get_or_create = ("tournament",)

    tournament = factory.SubFactory(TournamentFactory)


def make_swiss_stage_with_completed_round_1(*, name_prefix="T", n_entries=4, public=True):
    """Build a Swiss stage with round 1 already complete (every match
    COMPLETED) and return ``(tournament, league, stage, teams)``.

    Use this from any test that needs the next-round CTA / generator
    to be unblocked. ``_swiss_stage(with_round_1=True)`` only seeds
    an empty StageRound row, which no longer counts as a complete
    previous round (see commit 50e6697); callers that want a
    "ready-to-pair-round-2" fixture should reach for this helper
    instead.

    Pairing scheme: teams are paired off in input order, with the
    lower-index team winning each match 2-1. Bye rows are not
    created (callers needing odd-N can drop one entry post-hoc, or
    extend this helper).

    Lives in ``soccer.tests.factories`` rather than a per-app helper
    so both ``core/tests/`` (next-round confirm view) and
    ``soccer/tests/`` (Progress CTA visibility) can import a single
    canonical fixture function.
    """
    from django.utils import timezone

    from core.models import StageEntry  # noqa: F401  -- used via StageEntryFactory below
    from core.tests.factories import (
        LeagueFactory,
        StageEntryFactory,
        StageFactory,
        StageRoundFactory,
        TournamentFactory,
        UserFactory,
    )

    tournament = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    teams = [TeamFactory(league=league, name=f"{name_prefix}{i}") for i in range(n_entries)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    rd1 = StageRoundFactory(stage=stage, index=1)
    pairs = [(teams[i], teams[i + 1]) for i in range(0, len(teams) - 1, 2)]
    for home, away in pairs:
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=home,
            away_team=away,
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )
    return tournament, league, stage, teams


class LeagueInspectionProfileFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.LeagueInspectionProfile"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    category = LeagueInspectionProfile.Category.INFRARED
    robots_per_team = 2


class RobotFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Robot"

    team = factory.SubFactory(TeamFactory)
    number = factory.Sequence(lambda n: n + 1)


class ModuleFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Module"

    tournament = factory.SubFactory(TournamentFactory)
    mac_address = factory.Sequence(lambda n: f"A1:B2:C3:D4:E5:{n % 100:02X}")
    module_type = "comm"


class InspectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Inspection"

    robot = factory.SubFactory(RobotFactory)
    inspection_date = factory.LazyFunction(datetime.date.today)
    result = Inspection.Result.PASS


class RobotPhotoFactory(factory.django.DjangoModelFactory):
    """Writes a real 10x10 PNG, so point ``settings.MEDIA_ROOT`` at a tmp dir first."""

    class Meta:
        model = "soccer.RobotPhoto"

    robot = factory.SubFactory(RobotFactory)
    image = factory.django.ImageField(filename="robot.png", format="PNG", width=10, height=10)
