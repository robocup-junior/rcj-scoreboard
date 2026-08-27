"""factory-boy factories for soccer models."""

import datetime

import factory
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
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
    SoccerStageConfig,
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
    to be unblocked. (core/tests/test_swiss_round_views.py keeps its
    own ``_swiss_stage`` helper that also builds completed round-1
    matches — an empty StageRound row stopped counting as a complete
    previous round in commit 50e6697 — but it differs in shape: it
    returns ``(tournament, stage)`` only and adds a bye match for an
    odd number of entries.)

    Pairing scheme: teams are paired off in input order, with the
    lower-index team winning each match 2-1. Bye rows are not
    created (callers needing odd-N can drop one entry post-hoc, or
    extend this helper).

    Lives in ``soccer.tests.factories`` rather than a per-app helper
    so both ``core/tests/`` (next-round confirm view) and
    ``soccer/tests/`` (Progress CTA visibility) can import a single
    canonical fixture function.
    """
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


def make_scored_rr_source(*, n_teams=4, league=None):
    """Build a source RR stage with ``n_teams`` active entries and a
    fully-played single-leg round-robin between them.

    Returns ``(source_stage, team_list)``. Teams play in name order:
    team i beats team j iff i < j, score 1:0 — this yields a clean,
    deterministic standings order (T1 > T2 > ...) for assertions.
    """
    if league is None:
        league = LeagueFactory()
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=f"T{i}", start_number=i) for i in range(1, n_teams + 1)
    ]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            m = MatchFactory(stage=source, home_team=home, away_team=away)
            m.status = Match.Status.COMPLETED
            m.home_goals = 1
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()
    return source, teams


def make_source_with_cut_tie(league=None, *, names=("A", "B", "C")):
    """Build a 3-team RR source stage whose rank-2/rank-3 are tied on
    every sporting criterion and split only by start_number.

    Classic 3-cycle: A>B, B>C, C>A — all 1W-1L-0D, GD=0, H2H-equal.
    With an N=2 target, ranks 2 and 3 straddle the cut and the
    fallback decides qualification. Start numbers (1, 2, 3) are
    distinct so the fallback is deterministic. ``names`` relabels the
    three teams without changing the shape — the core view tests pass
    ``("Alpha", "Bravo", "Charlie")`` so their copy assertions hold.

    Returns ``(source, (a, b, c))``.
    """
    if league is None:
        league = LeagueFactory()
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    a, b, c = (
        TeamFactory(league=league, name=name, start_number=i)
        for i, name in enumerate(names, start=1)
    )
    for t in (a, b, c):
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for home, away in ((a, b), (b, c), (c, a)):
        m = MatchFactory(stage=source, home_team=home, away_team=away)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = reporter
        m.reported_at = timezone.now()
        m.save()
    return source, (a, b, c)


def make_se_target_with_source(*, source, se_bracket_size=4, refresh=False):
    """Build an SE target Stage with soccer_config pointing at ``source``.

    Uses SoccerStageConfigFactory then ``.update()`` so we don't have
    to pre-create the source before the target's order; the league is
    derived from ``source``. Callers that care about order should pass
    ``source.order`` explicitly when building the source stage. Pass
    ``refresh=True`` when the test reads the target instance's config
    afterwards and needs the updated FK visible on it.
    """
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=source.league,
        order=source.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)
    if refresh:
        target.refresh_from_db()
    return target


def link_seed_source(target, source):
    """Wire ``target.soccer_config.seed_source_stage`` to ``source``."""
    target.soccer_config.seed_source_stage = source
    target.soccer_config.save(update_fields=["seed_source_stage"])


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


def make_inspection_team():
    """League with a ``robots_per_team=1`` inspection profile plus one
    team in it. Returns ``(league, team)``.

    Deliberately does NOT create the robot row — the inspection views
    create robots on demand and several tests assert exactly that.
    Reach for :func:`make_robot_setup` when the robot must pre-exist.
    """
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def make_robot_setup():
    """``make_inspection_team()`` plus robot #1 pre-created.

    Returns ``(league, robot)``.
    """
    league, team = make_inspection_team()
    robot = RobotFactory(team=team, number=1)
    return league, robot


def robot_url_kwargs(league, team, number=1):
    """URL kwargs shared by the robot-scoped soccer views
    (``robot_inspection``, ``robot_module_register``,
    ``robot_module_attach``, ...)."""
    return {
        "slug": league.tournament.slug,
        "abbrev": league.abbrev,
        "team_pk": team.pk,
        "number": number,
    }


def robot_inspection_url(league, team, number=1):
    """URL of the ``soccer:robot_inspection`` page for ``team``'s
    robot ``number``."""
    return reverse("soccer:robot_inspection", kwargs=robot_url_kwargs(league, team, number))
