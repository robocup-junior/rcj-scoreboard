"""Tests for core.StageRound model."""

import pytest
from django.db import IntegrityError

from core.models import StageRound
from core.tests.factories import StageFactory


@pytest.mark.django_db
class TestStageRound:
    def test_create_minimal(self):
        stage = StageFactory()
        r = StageRound.objects.create(stage=stage, index=1)
        assert r.pk is not None
        assert r.created_at is not None
        assert str(r) == f"{stage} round 1"

    def test_unique_stage_index(self):
        stage = StageFactory()
        StageRound.objects.create(stage=stage, index=1)
        with pytest.raises(IntegrityError):
            StageRound.objects.create(stage=stage, index=1)

    def test_index_positive_constraint(self):
        stage = StageFactory()
        with pytest.raises(IntegrityError):
            StageRound.objects.create(stage=stage, index=0)

    def test_cascade_delete_from_stage(self):
        """Deleting the Stage cascades to StageRound (no referenced
        matches yet — the RESTRICT on Match.stage_round is a separate
        concern, tested in soccer/tests/test_swiss_fixtures.py)."""
        stage = StageFactory()
        StageRound.objects.create(stage=stage, index=1)
        stage.delete()
        assert StageRound.objects.count() == 0

    def test_ordering(self):
        stage = StageFactory()
        r3 = StageRound.objects.create(stage=stage, index=3)
        r1 = StageRound.objects.create(stage=stage, index=1)
        r2 = StageRound.objects.create(stage=stage, index=2)
        assert list(StageRound.objects.filter(stage=stage)) == [r1, r2, r3]

    def test_reverse_relation_name(self):
        stage = StageFactory()
        r1 = StageRound.objects.create(stage=stage, index=1)
        r2 = StageRound.objects.create(stage=stage, index=2)
        assert list(stage.stage_rounds.all()) == [r1, r2]
