"""Actual and counted score on every result view, with the cap rule as tooltip (#433), and
the Schedule page's "Not scheduled" status (D-SCH-1, #376)."""

import re

import pytest
from django.urls import reverse

from core.tests.factories import StageEntryFactory
from soccer.results.scoring import cap_rule_text
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db

COUNTED = "15\N{EN DASH}3 (counts as 13\N{EN DASH}3)"
RULE = cap_rule_text(10)


def _capped(stage):
    """A 15:3 win under the league's default 10-goal cap, with entered teams."""
    assert stage.league.goal_diff_cap == 10
    match = MatchFactory(stage=stage)
    for team in (match.home_team, match.away_team):
        StageEntryFactory(stage=stage, team=team)
    return report_match(match, 15, 3)


def _score_span(html):
    """The ``<span …>`` rendering the counted result, or ``None``."""
    found = re.search(rf"<span[^>]*>{re.escape(COUNTED)}</span>", html)
    return found.group(0) if found else None


def _assert_explained(html):
    span = _score_span(html)
    assert span is not None, "the actual and the counted score are both shown"
    assert f'title="{RULE}"' in span


def test_schedule_shows_a_score_the_cap_left_alone_without_a_tooltip(
    client, public_tournament, stage
):
    report_match(MatchFactory(stage=stage), 4, 2)
    html = client.get(
        reverse("soccer:schedule", kwargs={"slug": public_tournament.slug})
    ).content.decode()
    assert re.search(r'<span class="progress-result mono">4\N{EN DASH}2</span>', html)
    assert "data-cap-rule" not in html


def test_enter_results_explains_the_counted_score(scorer_client, tournament, stage):
    _capped(stage)
    html = scorer_client.get(reverse("soccer:results_entry", kwargs={"slug": tournament.slug}))
    _assert_explained(html.content.decode())
