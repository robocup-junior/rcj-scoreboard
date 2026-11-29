"""core.StageRound model."""

import pytest
from django.db import IntegrityError

from core.models import StageRound
from core.tests.factories import StageFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("index", [0, 1])
def test_index_must_be_positive_and_unique_per_stage(index):
    stage = StageFactory()
    StageRound.objects.create(stage=stage, index=1)
    with pytest.raises(IntegrityError):
        StageRound.objects.create(stage=stage, index=index)
