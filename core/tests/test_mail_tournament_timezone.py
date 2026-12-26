"""Mail table timestamps use the tournament's advertised timezone, including midnight."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail.models import Mailing
from core.tests.factories import TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

INSTANT = dt.datetime(2030, 3, 14, 23, 30, tzinfo=dt.UTC)
ZONES = [("Europe/Bratislava", "2030-03-15", "Fri 15 Mar 00:30 CET")]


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
