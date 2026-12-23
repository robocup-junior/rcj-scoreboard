"""core.StageRound model."""

import pytest
from django.db import IntegrityError, transaction

from core.models import StageRound
from core.tests.factories import StageFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_index_must_be_positive_and_unique_per_stage():
    stage = StageFactory()
    StageRound.objects.create(stage=stage, index=1)
    for index in (0, 1):
        with pytest.raises(IntegrityError), transaction.atomic():
            StageRound.objects.create(stage=stage, index=index)
