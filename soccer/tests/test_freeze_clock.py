"""Freezing a stage's teams never violates ``frozen_at >= entered_at``, even when the clock steps back."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures.common import freeze_active_entries

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_a_clock_that_stepped_back_still_freezes_the_entries(monkeypatch):
    stage = StageFactory()
    StageEntryFactory(stage=stage)
    past = timezone.now() - datetime.timedelta(hours=1)
    monkeypatch.setattr("soccer.fixtures.common.timezone.now", lambda: past)
    freeze_active_entries(stage)
    entry = StageEntry.objects.get(stage=stage)
    assert entry.frozen_at >= entry.entered_at
    log = LogEntry.objects.filter(object_pk=str(entry.pk), action=LogEntry.Action.UPDATE).latest(
        "id"
    )
    assert log.changes_dict["frozen_at"][1].startswith(str(entry.frozen_at)[:26])
