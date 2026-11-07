"""MAT-8 a: a scored item without a rubric is a setup to-do."""

import pytest

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.models import Document
from documents.tests.factories import SITE_TYPE_NAMES, seed_standard

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    league = LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")
    seed_standard(league)
    return league


def _rubric_todos(league):
    from core.scopes import StaffSnapshot
    from core.todo import TodoContext, league_todo

    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
    )
    return [i for i in league_todo(league, ctx=ctx) if i.step == "item_rubric"]


def test_a_scored_item_without_a_rubric_is_a_todo_until_one_is_set(league):
    """'Poster (SOC) has no rubric yet'; unscored items never ask for one."""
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
