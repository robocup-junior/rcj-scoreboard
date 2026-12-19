"""Helpers shared between tests, moved out of ``test_team_contact_messaging``."""

import pytest
from django.urls import reverse
from django.utils.timezone import now

from core.models import TeamContact
from core.tests.factories import TeamFactory
from tests.helpers import team_edit_token


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Robo Wolves")


def _contact(team, email="a@example.test", **kwargs):
    if kwargs.get("discord_handle") or kwargs.get("phone") or kwargs.get("keep_after_archive"):
        kwargs.setdefault("consent_at", now())
    return TeamContact.objects.create(team=team, email=email, **kwargs)


def _edit_url(team):
    return reverse(
        "tournament:team_edit",
        kwargs={"slug": team.league.tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )


def _post(team, rows, name="Robo Wolves"):
    data = {
        "name": name,
        "token": team_edit_token(team),
        "contacts-TOTAL_FORMS": str(len(rows)),
        "contacts-INITIAL_FORMS": str(sum("id" in row for row in rows)),
    }
    for i, row in enumerate(rows):
        data |= {f"contacts-{i}-{key}": value for key, value in row.items()}
    return data
