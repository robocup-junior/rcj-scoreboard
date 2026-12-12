"""Optional automatic pairing of the next Swiss round (R47)."""

import json

import pytest
from django.urls import reverse

from core.models import StageRound
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from soccer.fixtures import generate_swiss_round
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.services.swiss_auto_pair import auto_pair_next_round
from soccer.tests.factories import make_soccer_stage, report_match
from soccer.tests.swiss_fixtures_helpers import _play

pytestmark = pytest.mark.django_db


def _stage(*, auto, rounds=3, league=None, n=4):
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SWISS, entries=n, league=league, swiss_rounds=rounds, auto_pair_next_round=auto
    )
    return stage


def _paired(stage):
    return StageRound.objects.filter(stage=stage, paired_at__isnull=False).count()


def _finish_round(round_):
    """Play every match but the last, then return the last one unplayed."""
    regular = list(round_.matches.filter(is_bye=False).order_by("sequence"))
    for m in regular[:-1]:
        report_match(m, 2, 1)
    return regular[-1]


def test_the_setting_is_off_by_default():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    assert stage.soccer_config.auto_pair_next_round is False


def test_off_nothing_is_paired_when_the_round_completes(host):
    stage = _stage(auto=False)
    round_one = generate_swiss_round(stage)
    _play(round_one)

    last = round_one.matches.filter(is_bye=False).order_by("sequence").last()
    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1


def test_on_the_next_round_is_paired_once_all_results_are_in(host):
    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    last = _finish_round(round_one)

    report_match(last, 1, 0)
    paired = auto_pair_next_round(last, actor=host)

    assert paired is not None and paired.index == 2 and paired.paired_at is not None
    assert _paired(stage) == 2
    assert Match.objects.filter(stage_round=paired, home_team__isnull=False).count() == 2
    # A repeated call (the same save again) does not pair round 3.
    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 2


def test_on_nothing_is_paired_while_a_result_is_missing(host):
    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    matches = list(round_one.matches.filter(is_bye=False).order_by("sequence"))
    report_match(matches[0], 2, 1)

    assert auto_pair_next_round(matches[0], actor=host) is None
    assert _paired(stage) == 1


def test_never_pairs_past_the_last_round(host):
    stage = _stage(auto=True, rounds=1)
    round_one = generate_swiss_round(stage)
    _play(round_one)
    last = round_one.matches.filter(is_bye=False).order_by("sequence").last()

    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1


def test_an_older_round_result_does_not_trigger_pairing(host):
    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    _play(round_one)
    generate_swiss_round(stage)
    old = round_one.matches.filter(is_bye=False).first()

    assert auto_pair_next_round(old, actor=host) is None
    assert _paired(stage) == 2


def test_an_archived_tournament_pairs_nothing(host):
    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    last = _finish_round(round_one)
    report_match(last, 1, 0)
    tournament = stage.league.tournament
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])

    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1


def test_saving_the_last_result_through_the_endpoint_pairs_the_next_round(
    scorer_client, league, scorer
):
    stage = _stage(auto=True, league=league)
    round_one = generate_swiss_round(stage)
    last = _finish_round(round_one)
    slug = league.tournament.slug
    url = reverse("soccer:match_result_json", kwargs={"slug": slug, "number": last.number})

    response = scorer_client.post(
        url,
        data=json.dumps({"home_goals": 1, "away_goals": 0, "version": last.version}),
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    assert _paired(stage) == 2


def test_the_todo_asks_the_host_to_place_and_publish_the_paired_round(host):
    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    last = _finish_round(round_one)
    report_match(last, 1, 0)
    auto_pair_next_round(last, actor=host)

    league = stage.league
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), now=None, leagues=[league]
    )
    items = [i for i in league_todo(league, ctx=ctx) if i.step == "swiss_round_ready"]
    assert len(items) == 1
    assert "Round 2 is paired" in items[0].title
    assert "schedule and publish" in items[0].title


def test_an_automatically_paired_round_stays_internal_even_when_round_one_is_published(host):
    from core.visibility import Visibility
    from soccer.publish.matches import publish_quietly

    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    last = _finish_round(round_one)
    publish_quietly(round_one.matches.all())

    report_match(last, 1, 0)
    paired = auto_pair_next_round(last, actor=host)

    new = Match.objects.filter(stage_round=paired)
    assert new.exists()
    assert not new.exclude(visibility=Visibility.INTERNAL).exists()
    assert not new.filter(publish_prompt_pending=True).exists()


def test_v1_6_a_failing_plan_is_logged_and_swallowed(host, monkeypatch):
    from soccer.fixtures import FixtureGenerationError
    from soccer.views import swiss as swiss_views

    stage = _stage(auto=True)
    round_one = generate_swiss_round(stage)
    last = _finish_round(round_one)
    report_match(last, 1, 0)

    def boom(_stage):
        raise FixtureGenerationError("cannot be paired")

    monkeypatch.setattr(swiss_views, "build_next_round_plan", boom)

    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1
