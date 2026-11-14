"""factory-boy factories for the inspection models."""

import datetime

import factory

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from inspection.models import Inspection


class LeagueInspectionFactory(factory.django.DjangoModelFactory):
    """A league's inspection setup and, unless ``mode=None``, the inspection point that makes the
    league inspected.

    ``mode`` (default once a day: most tests describe that rule) and ``category`` (default
    Infrared) are not fields any more: they pick the point's moment and the rulebook template its
    own checklist ("<League> checklist") is copied from.
    """

    class Meta:
        model = "inspection.LeagueInspection"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    robots_per_team = 2

    @classmethod
    def _create(
        cls,
        model_class,
        *args,
        mode="daily",
        category="infrared",
        **kwargs,
    ):
        from inspection.checklists import seed_league_checklist
        from inspection.models import ChecklistTemplate, InspectionPoint

        setup = super()._create(model_class, *args, **kwargs)
        if mode is None:
            return setup
        moment, name = {
            "once": ("once", "Check-in"),
            "daily": ("daily", "Each morning"),
            "every_game": ("before_each", "Before each match"),
        }[str(mode)]
        league = setup.league
        checklist = ChecklistTemplate.objects.filter(
            tournament=league.tournament, name=f"{league.name} checklist"
        ).first() or seed_league_checklist(league, str(category))
        InspectionPoint.objects.create(league=league, name=name, moment=moment, checklist=checklist)
        return setup


class RobotFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.Robot"

    team = factory.SubFactory(TeamFactory)
    number = factory.Sequence(lambda n: n + 1)


class ChecklistTemplateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.ChecklistTemplate"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Checklist {n}")
    sport = "soccer"


class InspectionPointFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.InspectionPoint"

    league = factory.SubFactory(LeagueFactory)
    name = "Check-in"
    moment = "once"


class InspectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.Inspection"

    robot = factory.SubFactory(RobotFactory)
    inspection_date = factory.LazyFunction(datetime.date.today)
    result = Inspection.Result.PASS


class PhotoFactory(factory.django.DjangoModelFactory):
    """Writes a real 10x10 PNG, so point ``settings.MEDIA_ROOT`` at a tmp dir first."""

    class Meta:
        model = "inspection.Photo"

    robot = factory.SubFactory(RobotFactory)
    image = factory.django.ImageField(filename="robot.png", format="PNG", width=10, height=10)
