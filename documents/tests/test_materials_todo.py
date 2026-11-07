"""#402 PR8: the to-do list of required materials a team has not handed in."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.hub import materials_todo
from documents.models import Document, Submission
from documents.tests.factories import SITE_TYPE_NAMES, seed_standard

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    league = LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")
    seed_standard(league)
    return league


def _set(league, kind, **fields):
    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES[kind])
    for name, value in fields.items():
        setattr(config, name, value)
    config.save()
    return config


def _key(document):
    return next(k for k, name in SITE_TYPE_NAMES.items() if name == document.type.name)


def _keys(todo):
    return {g["key"]: [(i["team"].name, _key(i["config"])) for i in g["items"]] for g in todo}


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
    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["tdp"])
    Submission.objects.create(portal=team.portal, document=config, submitted_at=now)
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
    Submission.objects.create(
        portal=team.portal,
        document=Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["tdp"]),
        deadline=now - timedelta(days=1),
    )
    assert _keys(materials_todo(league.tournament, now=now)) == {"overdue": [("Alpha", "tdp")]}


def test_the_list_is_on_the_hub_and_its_query_count_is_flat(client, league):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    TeamFactory(league=league, name="Alpha")
    page = client.get(reverse("documents:hub", kwargs={"slug": league.tournament.slug}))
    assert "Required documents still missing" in page.content.decode()

    def count():
        with CaptureQueriesContext(connection) as ctx:
            materials_todo(league.tournament)
        return len(ctx)

    few = count()
    TeamFactory.create_batch(25, league=league)
    assert count() == few


def _rubric_todos(league):
    from core.scopes import StaffSnapshot
    from core.todo import TodoContext, league_todo

    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
    )
    return [i for i in league_todo(league, ctx=ctx) if i.step == "item_rubric"]


def test_a_scored_item_without_a_rubric_is_a_todo_until_one_is_set(league):
    """MAT-8 a: 'Poster (SOC) has no rubric yet'; unscored items never ask for one."""
    from documents.review import sync_review_blocks
    from documents.tests.factories import tournament_type

    assert _rubric_todos(league) == []
    poster = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["poster"])
    journal = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["journal"])
    poster.review_blocks.all().delete()
    journal.review_blocks.all().delete()
    titles = [i.title for i in _rubric_todos(league)]
    assert titles == ["Poster (SOC) has no rubric yet"]
    sync_review_blocks(league, tournament_type(league.tournament, "poster").rubric, config=poster)
    assert _rubric_todos(league) == []
