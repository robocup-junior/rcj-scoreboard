"""factory-boy factories for soccer models."""

import factory

from core.tests.factories import StageFactory


class SoccerStageConfigFactory(factory.django.DjangoModelFactory):
    """Builds a ``SoccerStageConfig`` whose type-specific fields match
    the stage's ``stage_type``. Defaults: ``rr_legs=1`` for RR,
    ``swiss_rounds=3`` for Swiss, ``se_bracket_size=4`` for SE. Callers
    can override any field."""

    class Meta:
        model = "soccer.SoccerStageConfig"

    stage = factory.SubFactory(StageFactory)

    @factory.lazy_attribute
    def rr_legs(self):
        return 1 if self.stage.stage_type == "round_robin" else None

    @factory.lazy_attribute
    def swiss_rounds(self):
        return 3 if self.stage.stage_type == "swiss" else None

    @factory.lazy_attribute
    def se_bracket_size(self):
        return 4 if self.stage.stage_type == "single_elim" else None
