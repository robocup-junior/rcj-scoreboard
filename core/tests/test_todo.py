"""The to-do engine (#386): one test per state, urgency buckets, next step, query counts."""

import datetime

import pytest
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.setup.todo import (
    TodoContext,
    Urgency,
    league_todo,
)
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from rescue.tests import factories as rescue_factories
from soccer.fixtures import generate_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import (
    SoccerStageConfigFactory,
    report_match,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)
UTC = datetime.UTC


def _items(league, *, staff=HOST, now=None):
    tournament = league.tournament
    ctx = TodoContext.load(tournament, staff=staff, now=now, leagues=[league])
    return league_todo(league, ctx=ctx)


def _by_step(items, step, stage=None):
    found = [i for i in items if i.step == step and (stage is None or i.stage == stage)]
    assert len(found) == 1, (step, [i.key for i in items])
    return found[0]


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer", league_type="soccer")


def _report_all(stage):
    for match in stage.matches.filter(is_bye=False, status=Match.Status.SCHEDULED):
        report_match(match, 1, 0)


# --- setup -------------------------------------------------------------------------------


# --- soccer stages -------------------------------------------------------------------------


def _semis(league, *, seeded):
    stage = StageFactory(league=league, name="Semis", stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(
        stage=stage,
        se_bracket_size=4,
        knockout_format="single_round",
        third_place_match=False,
    )
    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed if seeded else None)
    generate_single_elim(stage)
    _report_all(stage)
    return stage


def test_a_single_round_stage_asks_for_the_places_by_hand_only_with_level_losers(soccer):
    """Slow: generates and plays two four-team knockout stages."""

    with unlogged_writes("test data: entries without a seed"):
        stage = _semis(soccer, seeded=False)
    items = [i for i in _items(soccer) if i.step.startswith("shared_place_")]
    assert sorted(i.step for i in items) == ["shared_place_1", "shared_place_3"]
    assert all("share place" in i.title and "set the places by hand" in i.title for i in items)
    assert all(i.stage == stage for i in items)
    seeded = LeagueFactory(tournament=soccer.tournament, abbrev="SD", league_type="soccer")
    _semis(seeded, seeded=True)
    assert not [i for i in _items(seeded) if i.step.startswith("shared_place_")]


# --- rescue and documents -------------------------------------------------------------------


@pytest.fixture
def rescue(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="RL", name="Line", league_type="rescue")
    from rescue.league_provisioning import provision_rescue_league

    provision_rescue_league(league, "line")
    return league


def _doc_items(league, step):
    return [i for i in _items(league) if i.step == step]


def test_rescue_setup_overdue_runs_and_document_to_dos(rescue):
    """Slow: provisions a Rescue league and builds its map, rounds, run and documents."""

    from documents.tests.factories import DocumentFactory, ReviewBlockFactory, ReviewerFactory

    items = _items(rescue)
    stage = rescue.stages.get(name="Main competition")
    assert not _by_step(items, "map", stage).done
    settings = _by_step(items, "ranking_settings", stage)
    assert not settings.required
    # It opens the league's card on the Runs tab of Ranking, where the settings are.
    ranking = reverse("rescue:ranking_runs", kwargs={"slug": rescue.tournament.slug})
    assert settings.url == f"{ranking}?league={rescue.pk}&once=1"
    rescue_factories.RescueMapFactory(stage=stage, is_finished=True)
    rescue_factories.RescueFieldFactory(tournament=rescue.tournament)
    TeamFactory(league=rescue)
    items = _items(rescue)
    for step in ("map", "fields", "teams"):
        assert _by_step(items, step, stage if step == "map" else None).done, step
    assert _by_step(items, "schedule_runs", stage).hint == "Set up the rounds first."
    rescue_factories.RescueRoundFactory(stage=stage)
    assert _by_step(_items(rescue), "schedule_runs", stage).hint == ""

    # A run past its start without a score is overdue.
    start = datetime.datetime(2099, 1, 1, 9, tzinfo=UTC)
    rescue_factories.RescueRunFactory(stage=stage, start_time=start)
    now = start + datetime.timedelta(minutes=30)
    item = _by_step(_items(rescue, now=now), "enter_results", stage)
    assert not item.done
    assert item.due == start
    assert item.urgency(now) == Urgency.OVERDUE
    before = _by_step(_items(rescue, now=start - datetime.timedelta(hours=1)), "enter_results")
    assert before.done

    # Documents without a deadline: one to-do per league; "off" ones are not counted.
    assert _doc_items(rescue, "item_deadline") == []
    poster = DocumentFactory(league=rescue, name="Poster", requirement="required")
    late = DocumentFactory(league=rescue, name="Safety", requirement="optional")
    DocumentFactory(league=rescue, name="Hidden", requirement="off")
    [item] = _doc_items(rescue, "item_deadline")
    assert item.title == "2 documents in RL have no deadline"
    assert item.url == reverse("documents:hub", kwargs={"slug": rescue.tournament.slug})
    assert not item.required and not item.done
    late.default_deadline = datetime.datetime(2099, 3, 1, tzinfo=UTC)
    late.save()
    assert _doc_items(rescue, "item_deadline")[0].title == "1 document in RL has no deadline"

    # A document that counts toward the ranking needs a rubric (not an unscored one).
    assert _doc_items(rescue, "item_rubric") == []
    DocumentFactory(
        league=rescue,
        name="Vote",
        requirement="required",
        counts_toward_ranking=True,
        scoring={"unscored": True},
    )
    poster.counts_toward_ranking = True
    poster.save()
    [item] = _doc_items(rescue, "item_rubric")
    assert item.title == "Poster (RL) has no rubric yet"
    assert item.required and not item.done
    assert item.url == reverse(
        "documents:settings",
        kwargs={"slug": rescue.tournament.slug, "abbrev": "RL", "pk": poster.pk},
    )
    # With a rubric it needs reviewers.
    assert _doc_items(rescue, "item_reviewers") == []  # no rubric: nothing to review yet
    ReviewBlockFactory(document=poster)
    assert _doc_items(rescue, "item_rubric") == []
    [item] = _doc_items(rescue, "item_reviewers")
    assert item.required and item.url == reverse(
        "documents:reviewers", kwargs={"slug": rescue.tournament.slug}
    )
    ReviewerFactory(league=rescue)
    assert _doc_items(rescue, "item_reviewers") == []


# --- urgency ------------------------------------------------------------------------------


# -- needed first, and the count a folded dashboard card shows ------------------------------------
