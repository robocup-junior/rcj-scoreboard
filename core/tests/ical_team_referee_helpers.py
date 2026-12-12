"""Helpers shared between tests, moved out of ``test_ical_team_referee``."""

import icalendar
from django.test import Client
from django.urls import reverse

from core.models import TeamContact
from core.tests.factories import UserFactory


def feed(link):
    response = Client().get(reverse("core:ical_feed", args=[link.token]))
    return response, list(icalendar.Calendar.from_ical(response.content).walk("VEVENT")) if (
        response.status_code == 200
    ) else []


def contact_client(team, email="mum@example.org"):
    user = UserFactory(email=email)
    TeamContact.objects.create(team=team, email=email, kind="mentor")
    client = Client()
    client.force_login(user)
    return client, user
