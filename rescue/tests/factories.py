"""factory-boy factories for rescue models."""

import factory

from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE


class RescueRoundFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueRound"

    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    name = factory.Sequence(lambda n: f"R{n}")


class RescueFieldFactory(factory.django.DjangoModelFactory):
    """A rescue field: a location in the rescue group."""

    class Meta:
        model = "core.Field"

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    group = "rescue"
    name = factory.Sequence(lambda n: f"F{n}")
    short_name = factory.LazyAttribute(lambda o: o.name[:20])


class RescueMapFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueMap"

    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    name = factory.Sequence(lambda n: f"M{n}")
    width = 4
    length = 4


class RescueMazeMapFactory(RescueMapFactory):
    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_MAZE,
    )


class RescueRunFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueRun"

    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    field = factory.LazyAttribute(
        lambda o: RescueFieldFactory(tournament=o.stage.league.tournament)
    )
    map = factory.LazyAttribute(lambda o: RescueMapFactory(stage=o.stage))
