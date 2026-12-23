"""Outgoing-mail day filters apply before the stored history limit."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import OutboundEmail
from core.tests.factories import TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("status", "newer_count"),
    [("sent", 300), ("error", 300), ("sent", 0), ("error", 0)],
    ids=["sent-behind-limit", "error-behind-limit", "sent-within-limit", "error-within-limit"],
)
def test_explicit_log_day_finds_history_before_applying_the_row_limit(client, newer_count, status):
    now = timezone.now().replace(microsecond=0)
    old = now - dt.timedelta(days=2)
    tournament = TournamentFactory(timezone="UTC")
    client.force_login(make_caller("host", tournament))
    historical = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="mentor@example.test",
        subject="Historical selected-day message",
        kind="compose",
        status=status,
        sent_at=old if status == "sent" else None,
    )
    OutboundEmail.objects.filter(pk=historical.pk).update(created_at=old)
    OutboundEmail.objects.bulk_create(
        [
            OutboundEmail(
                tournament=tournament,
                to_email="mentor@example.test",
                subject=f"Newer message {index}",
                kind="compose",
                status="sent",
                sent_at=now,
            )
            for index in range(newer_count)
        ]
    )
    url = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    response = client.get(url, {"day": old.date().isoformat()})
    assert response.status_code == 200
    assert response.context["f"].days == {old.date()}
    rows = response.context["past"]
    assert [row.pk for row in rows] == [historical.pk]
    assert b"Historical selected-day message" in response.content
    assert b"Newer message 0" not in response.content
