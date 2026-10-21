"""core.StageRound model."""

import pytest
from django.db import IntegrityError

from core.models import StageRound
from core.tests.factories import StageFactory

pytestmark = pytest.mark.django_db


def test_rounds_order_by_index_and_render_their_stage():
    stage = StageFactory()
    rounds = {index: StageRound.objects.create(stage=stage, index=index) for index in (3, 1, 2)}
    assert list(stage.stage_rounds.all()) == [rounds[1], rounds[2], rounds[3]]
    assert str(rounds[1]) == f"{stage} round 1"


@pytest.mark.parametrize("index", [0, 1])
def test_index_must_be_positive_and_unique_per_stage(index):
    stage = StageFactory()
    StageRound.objects.create(stage=stage, index=1)
    with pytest.raises(IntegrityError):
        StageRound.objects.create(stage=stage, index=index)


def test_stage_delete_cascades_to_rounds():
    stage = StageFactory()
    StageRound.objects.create(stage=stage, index=1)
    stage.delete()
    assert not StageRound.objects.exists()
