"""Optional automatic pairing of the next Swiss round (R47)."""

import json

import pytest
from django.urls import reverse

from core.models import StageRound
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.visibility import Visibility
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.publish.matches import publish_quietly
from soccer.services.swiss_auto_pair import auto_pair_next_round
from soccer.tests.factories import make_soccer_stage, report_match
from soccer.tests.swiss_fixtures_helpers import _play
from tests.facets import run_facets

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


def facet_the_setting_is_off_by_default_and_then_nothing_is_paired_when_the_round_completes(host):
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    assert stage.soccer_config.auto_pair_next_round is False
    round_one = generate_fixtures(stage).round
    _play(round_one)

    last = round_one.matches.filter(is_bye=False).order_by("sequence").last()
    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1


def facet_on_the_next_round_is_paired_once_all_results_are_in_and_stays_internal(host):
    stage = _stage(auto=True)
    round_one = generate_fixtures(stage).round
    publish_quietly(round_one.matches.all())
    matches = list(round_one.matches.filter(is_bye=False).order_by("sequence"))
    report_match(matches[0], 2, 1)
    # While a result is missing nothing is paired.
    assert auto_pair_next_round(matches[0], actor=host) is None
    assert _paired(stage) == 1
    last = _finish_round(round_one)
    assert auto_pair_next_round(last, actor=host) is None  # the last one is still unplayed

    report_match(last, 1, 0)
    paired = auto_pair_next_round(last, actor=host)

    assert paired is not None and paired.index == 2 and paired.paired_at is not None
    assert _paired(stage) == 2
    assert Match.objects.filter(stage_round=paired, home_team__isnull=False).count() == 2
    # A repeated call (the same save again) does not pair round 3; nor does an older result.
    assert auto_pair_next_round(last, actor=host) is None
    assert auto_pair_next_round(matches[0], actor=host) is None
    assert _paired(stage) == 2
    # An automatically paired round stays internal even when round one is published.
    new = Match.objects.filter(stage_round=paired)
    assert not new.exclude(visibility=Visibility.INTERNAL).exists()
    assert not new.filter(publish_prompt_pending=True).exists()

    # The to-do asks the host to place and publish the paired round.
    league = stage.league
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), now=None, leagues=[league]
    )
    items = [i for i in league_todo(league, ctx=ctx) if i.step == "swiss_round_ready"]
    assert len(items) == 1
    assert "Round 2 is paired" in items[0].title
    assert "schedule and publish" in items[0].title

    # A failing pairing is logged and swallowed.
    _play(paired)
    last = paired.matches.filter(is_bye=False).order_by("sequence").last()

    def boom(_stage, **_kwargs):
        raise FixtureGenerationError("cannot be paired")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("soccer.services.swiss_auto_pair.generate_fixtures", boom)
        assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 2


def facet_never_pairs_past_the_last_round_and_an_archived_tournament_pairs_nothing(host):
    stage = _stage(auto=True, rounds=1)
    round_one = generate_fixtures(stage).round
    _play(round_one)
    last = round_one.matches.filter(is_bye=False).order_by("sequence").last()
    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1

    stage = _stage(auto=True)
    round_one = generate_fixtures(stage).round
    last = _finish_round(round_one)
    report_match(last, 1, 0)
    tournament = stage.league.tournament
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])
    assert auto_pair_next_round(last, actor=host) is None
    assert _paired(stage) == 1


def facet_saving_the_last_result_through_the_endpoint_pairs_the_next_round(
    scorer_client, league, scorer
):
    stage = _stage(auto=True, league=league)
    round_one = generate_fixtures(stage).round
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


def test_the_swiss_auto_pair(host, scorer_client, league, scorer):
    """Automatic pairing of the next Swiss round: one stage per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_the_setting_is_off_by_default_and_then_nothing_is_paired_when_the_round_completes,
        facet_on_the_next_round_is_paired_once_all_results_are_in_and_stays_internal,
        facet_never_pairs_past_the_last_round_and_an_archived_tournament_pairs_nothing,
        facet_saving_the_last_result_through_the_endpoint_pairs_the_next_round,
    )
