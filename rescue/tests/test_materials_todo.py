"""#402 PR8: the to-do list of required materials a team has not handed in."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, TeamDocument
from rescue.materials import ensure_soccer_materials, materials_todo
from rescue.portal import get_or_create_team_profile

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    league = LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")
    ensure_soccer_materials(league)
    return league


def _set(league, kind, **fields):
    config = DocumentConfig.objects.get(league=league, template_key=kind)
    for name, value in fields.items():
        setattr(config, name, value)
    config.save()
    return config


def _keys(todo):
    return {
        g["key"]: [(i["team"].name, i["config"].template_key) for i in g["items"]] for g in todo
    }


def test_only_required_missing_materials_are_listed_and_grouped_by_urgency(league):
    now = timezone.now()
    team = TeamFactory(league=league, name="Alpha")
    _set(league, "tdp", default_deadline=now - timedelta(hours=1))
    _set(league, "poster", default_deadline=now + timedelta(hours=5))
    # Video and journal are optional: never listed.
    todo = materials_todo(league.tournament, now=now)
    assert _keys(todo) == {
        "overdue": [("Alpha", "tdp")],
        "under_24h": [("Alpha", "poster")],
    }
    # Handing in removes it.
    config = DocumentConfig.objects.get(league=league, template_key="tdp")
    TeamDocument.objects.create(
        profile=get_or_create_team_profile(team), config=config, submitted_at=now
    )
    assert _keys(materials_todo(league.tournament, now=now)) == {"under_24h": [("Alpha", "poster")]}


def test_buckets_and_a_hard_close(league):
    now = timezone.now()
    TeamFactory(league=league, name="Alpha")
    _set(league, "tdp", default_deadline=now + timedelta(days=3))
    _set(league, "poster", default_deadline=now + timedelta(days=30))
    todo = materials_todo(league.tournament, now=now)
    assert _keys(todo) == {"under_7d": [("Alpha", "tdp")], "later": [("Alpha", "poster")]}
    _set(league, "tdp", default_deadline=now - timedelta(days=1), late_policy="closed")
    _set(league, "poster", default_deadline=None)
    todo = materials_todo(league.tournament, now=now)
    assert _keys(todo) == {"overdue": [("Alpha", "tdp")], "no_deadline": [("Alpha", "poster")]}
    assert todo[0]["items"][0]["closed"]


def test_a_team_deadline_and_an_off_material(league):
    now = timezone.now()
    team = TeamFactory(league=league, name="Alpha")
    _set(league, "tdp", default_deadline=now + timedelta(days=30))
    _set(league, "poster", requirement="off", enabled=False)
    TeamDocument.objects.create(
        profile=get_or_create_team_profile(team),
        config=DocumentConfig.objects.get(league=league, template_key="tdp"),
        deadline=now - timedelta(days=1),
    )
    assert _keys(materials_todo(league.tournament, now=now)) == {"overdue": [("Alpha", "tdp")]}


def test_the_list_is_on_the_hub_and_its_query_count_is_flat(client, league):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    TeamFactory(league=league, name="Alpha")
    page = client.get(reverse("materials:hub", kwargs={"slug": league.tournament.slug}))
    assert "Required materials still missing" in page.content.decode()

    def count():
        with CaptureQueriesContext(connection) as ctx:
            materials_todo(league.tournament)
        return len(ctx)

    few = count()
    TeamFactory.create_batch(25, league=league)
    assert count() == few
