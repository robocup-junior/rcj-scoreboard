"""A reminder must respect disabled change-notice preferences."""

import pytest

from core.models import NotificationOptIn, NotificationSettings, NotifiedItemState
from core.tests.test_notifications_planner import (
    at,
    change_world,
    deliveries,
    move,
    plan,
    raw,
)
from core.tests.test_notifications_planner import (
    world as world,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("disabled_by", ["recipient", "tournament"])
def test_reminder_does_not_include_changes_when_changes_are_disabled(world, disabled_by):
    change_world(world)
    if disabled_by == "recipient":
        raw(NotificationOptIn.objects.all()).update(changes=False)
    else:
        raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(changes_enabled=False)
    move(world, 15)

    plan(world, at(14, 30))

    reminder = deliveries("reminder").get()
    assert reminder.types == ["reminder"]
    assert not any("Changed since your last notice" in line for line in reminder.payload["lines"])
    assert NotifiedItemState.objects.get(email="h@example.test").pending_since is None
