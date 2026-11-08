"""factory-boy factories and builders for soccer models."""

import datetime

import factory

from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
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
    """Sets the type field matching ``stage.stage_type`` (RR 1 leg, Swiss 3 rounds, SE size 4)."""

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

    @factory.lazy_attribute
    def third_place_match(self):
        # As a stage created through the form starts: with the tick on.
        return True


class FieldAvailabilityFactory(factory.django.DjangoModelFactory):
    """A window inside the field's tournament dates, so the outside-range warning stays quiet."""

    class Meta:
        model = "soccer.FieldAvailability"

    field = factory.SubFactory(FieldFactory)
    date = factory.LazyAttribute(lambda o: o.field.tournament.start_date)
    starts_at = datetime.time(9, 0)
    ends_at = datetime.time(12, 0)


class MatchFactory(factory.django.DjangoModelFactory):
    """A valid ``scheduled`` Match between two fresh teams of the stage's league."""

    class Meta:
        model = "soccer.Match"

    stage = factory.SubFactory(StageFactory)
    sequence = factory.Sequence(lambda n: n + 1)
    home_team = factory.LazyAttribute(lambda o: TeamFactory(league=o.stage.league))
    away_team = factory.LazyAttribute(lambda o: TeamFactory(league=o.stage.league))
    status = Match.Status.SCHEDULED
    # Matches default to internal (staff only). The factory publishes them, so the many tests
    # that read a public or team page do not each have to say so; tests of the visibility rule
    # pass ``visibility="internal"`` explicitly.
    visibility = "published"


class RefereeFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Referee"

    tournament = factory.SubFactory(TournamentFactory)
    first_name = factory.Sequence(lambda n: f"Ref{n}")
    last_name = factory.Sequence(lambda n: f"Surname{n}")


class FieldHoursDayFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.FieldHoursDay"

    field = factory.SubFactory(FieldFactory)
    date = factory.LazyAttribute(lambda o: o.field.tournament.start_date)


class RefereeAvailabilityFactory(factory.django.DjangoModelFactory):
    """09:00-12:00 on the tournament's start date, in the tournament's timezone."""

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
    class Meta:
        model = "soccer.RefereeLeagueEligibility"

    referee = factory.SubFactory(RefereeFactory)
    league = factory.LazyAttribute(lambda o: LeagueFactory(tournament=o.referee.tournament))


class RefereeTeamConflictFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.RefereeTeamConflict"

    referee = factory.SubFactory(RefereeFactory)
    team = factory.LazyAttribute(
        lambda o: TeamFactory(league=LeagueFactory(tournament=o.referee.tournament))
    )


class MatchRefereeFactory(factory.django.DjangoModelFactory):
    """A ``MatchReferee`` that passes ``clean()`` whichever of ``match`` / ``referee`` is given.

    ``_create`` adds a covering availability window and league eligibility only when
    none exists, so tests can pre-seed a failing shape.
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
            # ``is not None``: ``timedelta(0)`` is falsy.
            eff_duration = (
                match.duration if match.duration is not None else datetime.timedelta(minutes=25)
            )
            match_end = match.scheduled_start + eff_duration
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
    """Swiss stage whose round 1 is fully completed; ``(tournament, league, stage, teams)``.

    Teams pair off in input order and the lower-index team wins 2-1; no bye rows.
    """
    from django.utils import timezone

    from core.tests.factories import StageEntryFactory, StageRoundFactory, UserFactory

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
    """A profile and, unless ``mode=None``, the inspection point that makes the league inspected.

    ``mode`` (default once a day: most tests describe that rule) and ``category`` (default
    Infrared) are not fields any more: they pick the point's moment and the rulebook template its
    own checklist ("<League> checklist") is copied from.
    """

    class Meta:
        model = "soccer.LeagueInspectionProfile"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    robots_per_team = 2

    @classmethod
    def _create(
        cls,
        model_class,
        *args,
        mode=LeagueInspectionProfile.Mode.DAILY,
        category=LeagueInspectionProfile.Category.INFRARED,
        **kwargs,
    ):
        from soccer.inspection_checklists import seed_league_checklist
        from soccer.models import InspectionChecklist, InspectionPoint

        profile = super()._create(model_class, *args, **kwargs)
        if mode is None:
            return profile
        moment, name = {
            "once": ("check_in", "Check-in"),
            "daily": ("each_morning", "Each morning"),
            "every_game": ("before_each_match", "Before each match"),
        }[str(mode)]
        league = profile.league
        checklist = InspectionChecklist.objects.filter(
            tournament=league.tournament, name=f"{league.name} checklist"
        ).first() or seed_league_checklist(league, str(category))
        InspectionPoint.objects.create(league=league, name=name, moment=moment, checklist=checklist)
        return profile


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


class InspectionChecklistFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.InspectionChecklist"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Checklist {n}")
    league_type = "soccer"


class InspectionPointFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.InspectionPoint"

    league = factory.SubFactory(LeagueFactory)
    name = "Check-in"
    moment = "check_in"


class InspectionCustomItemFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.InspectionCustomItem"

    tournament = factory.SubFactory(TournamentFactory)
    label = factory.Sequence(lambda n: f"Host item {n}")
    kind = "check"


class InspectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Inspection"

    robot = factory.SubFactory(RobotFactory)
    inspection_date = factory.LazyFunction(datetime.date.today)
    result = Inspection.Result.PASS


def make_soccer_stage(stage_type=STAGE_TYPE_ROUND_ROBIN, *, entries=0, league=None, **config):
    """``(stage, entries)``: a stage with its config and ``entries`` active entries seeded 1..n."""
    from core.tests.factories import StageEntryFactory

    stage = StageFactory(stage_type=stage_type, **({"league": league} if league else {}))
    SoccerStageConfigFactory(stage=stage, **config)
    return stage, [StageEntryFactory(stage=stage, seed=seed) for seed in range(1, entries + 1)]


def feed_cut(stage, last_place, *, first_place=1, **config):
    """A later round-robin stage that takes places ``first_place``-``last_place`` of ``stage``:
    the cut line on ``stage``'s standings (the receiving stage owns it)."""
    receiver = StageFactory(
        league=stage.league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=stage.order + 1
    )
    SoccerStageConfigFactory(
        stage=receiver,
        rr_legs=1,
        seed_source_stage=stage,
        takes_from_place=first_place,
        takes_to_place=last_place,
        **config,
    )
    return receiver


def report_match(match, home_goals=None, away_goals=None, *, status=None, reporter=None, **fields):
    """Save ``match`` as reported (completed unless ``status`` says otherwise) and refresh it."""
    from django.utils import timezone

    from core.tests.factories import UserFactory

    match.status = status or Match.Status.COMPLETED
    match.home_goals, match.away_goals = home_goals, away_goals
    for name, value in fields.items():
        setattr(match, name, value)
    match.reported_by = reporter or UserFactory()
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    return match


class RobotPhotoFactory(factory.django.DjangoModelFactory):
    """Writes a real 10x10 PNG, so point ``settings.MEDIA_ROOT`` at a tmp dir first."""

    class Meta:
        model = "soccer.RobotPhoto"

    robot = factory.SubFactory(RobotFactory)
    image = factory.django.ImageField(filename="robot.png", format="PNG", width=10, height=10)
