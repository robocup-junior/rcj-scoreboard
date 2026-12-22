"""Mail table timestamps use the tournament's advertised timezone, including midnight."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail.models import Mailing, OutboundEmail
from core.tests.factories import TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

INSTANT = dt.datetime(2030, 3, 14, 23, 30, tzinfo=dt.UTC)
ZONES = [
    ("Europe/Bratislava", "2030-03-15", "Fri 15 Mar 00:30 CET"),
    ("UTC", "2030-03-14", "Thu 14 Mar 23:30 UTC"),
]


@pytest.mark.parametrize("zone,day,shown", ZONES)
def test_outgoing_timestamp_matches_tournament_day_filter_at_local_midnight(
    client, zone, day, shown
):
    tournament = TournamentFactory(timezone=zone)
    client.force_login(make_caller("host", tournament))
    delivery = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="mentor@example.test",
        subject="Local-midnight message",
        kind="compose",
        status="queued",
        send_after=INSTANT,
    )
    before = OutboundEmail.objects.filter(pk=delivery.pk).values().get()
    url = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    with timezone.override("UTC"):
        response = client.get(url, {"day": day})
        other_day = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        excluded = client.get(url, {"day": other_day})
    assert response.status_code == excluded.status_code == 200
    assert [row.pk for row in response.context["future"]] == [delivery.pk]
    assert response.context["f"].days == {dt.date.fromisoformat(day)}
    assert excluded.context["future"] == []
    assert response.context["tz_name"] == zone
    assert f"<td>{shown}</td>".encode() in response.content
    assert OutboundEmail.objects.filter(pk=delivery.pk).values().get() == before


@pytest.mark.parametrize("zone,day,shown", ZONES)
def test_drafts_saved_timestamp_uses_the_tournament_timezone(client, zone, day, shown):
    tournament = TournamentFactory(timezone=zone)
    host = make_caller("host", tournament)
    client.force_login(host)
    draft = Mailing.objects.create(
        tournament=tournament, subject="Midnight draft", status="draft", created_by=host
    )
    Mailing.objects.filter(pk=draft.pk).update(updated_at=INSTANT)
    before = Mailing.objects.filter(pk=draft.pk).values().get()
    url = reverse("tournament:mail_drafts", kwargs={"slug": tournament.slug})
    with timezone.override("UTC"):
        response = client.get(url)
    assert response.status_code == 200
    assert response.context["tz_name"] == zone
    assert f"times in {zone}".encode() in response.content
    assert f"<td>{shown} by ".encode() in response.content
    assert Mailing.objects.filter(pk=draft.pk).values().get() == before
