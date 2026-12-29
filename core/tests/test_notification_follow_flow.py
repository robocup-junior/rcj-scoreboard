"""Follow lifecycle regressions using the real public and planner paths."""

import pytest
from django.urls import reverse

from core.models import (
    NotificationRecipientState,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications import outbox
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import at, follow, two_follows
from core.tests.notification_follow_helpers import world as world

pytestmark = pytest.mark.django_db


def test_stopping_one_follow_keeps_the_other_and_its_queued_reminder_unauthorized_or_kept(
    client, world
):
    first, second, reminder = two_follows(client, world)

    before = list(NotifiedItemState.objects.order_by("pk").values())
    marker = NotificationRecipientState.objects.get().pk
    assert client.post(reverse("core:notify_follow", args=[first.token])).status_code == 200
    assert follow(client, world).status_code == 302
    url = reverse("core:notify_confirm", args=[first.token])
    for _ in range(2):
        assert client.post(url).status_code == 200
        assert list(NotifiedItemState.objects.order_by("pk").values()) == before
        assert NotificationRecipientState.objects.get().pk == marker
        assert OutboundEmail.objects.filter(pk=reminder.pk, status="queued").exists()
    second.refresh_from_db()
    assert second.active, "confirming again preserves another active follow's queue and baseline"

    # The second team's reminder stops that follow, and an unrelated follow does not authorize it.
    assert client.post(reminder.payload["manage_path"]).status_code == 200
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.active and not second.active
    OutboundEmail.objects.filter(kind="follow_confirm").delete()
    result = outbox.drain(at(13, 51))
    reminder.refresh_from_db()
    assert result.sent == 0 and result.dropped == 1 and reminder.status == "dropped"
