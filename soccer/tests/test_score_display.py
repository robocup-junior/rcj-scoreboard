"""Actual and counted score on every result view, with the cap rule as tooltip (#433), and
the Schedule page's "Not scheduled" status (D-SCH-1, #376)."""

import datetime as dt
import re

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory, StageEntryFactory
from soccer.models import Match
from soccer.results.scoring import cap_rule_text, result_rule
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


def test_rule_names_the_cap_and_keeps_the_actual_score():
    assert "at most 10 goals of difference per match" in RULE
    assert "actual score is kept" in RULE


def test_rule_only_for_a_score_the_cap_cut(stage):
    capped = _capped(stage)
    assert result_rule(capped, 10) == RULE
    assert result_rule(capped, None) == ""
    close = report_match(MatchFactory(stage=stage), 4, 2)
    assert result_rule(close, 10) == ""
    forfeit = report_match(
        MatchFactory(stage=stage),
        15,
        0,
        status=Match.Status.FORFEITED,
        home_points=3,
        away_points=0,
    )
    assert result_rule(forfeit, 10) == ""


def test_public_schedule_shows_the_counted_score_with_the_rule(client, public_tournament, stage):
    _capped(stage)
    html = client.get(reverse("soccer:schedule", kwargs={"slug": public_tournament.slug}))
    _assert_explained(html.content.decode())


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


def test_progress_explains_the_counted_score(scorer_client, stage):
    _capped(stage)
    league = stage.league
    url = reverse(
        "soccer:stage_progress",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    _assert_explained(scorer_client.get(url).content.decode())


def test_public_fixtures_list_explains_the_counted_score(client_for, public_tournament, stage):
    _capped(stage)
    league = stage.league
    url = reverse(
        "tournament:entry_list",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    _assert_explained(client_for("referee").get(url).content.decode())


def _status_cell(html, code):
    row = html[html.index(code) :]
    found = re.search(r'<span class="status-pill status-scheduled">([^<]*)</span>', row)
    assert found, code
    return found.group(1)


@pytest.mark.parametrize("role", ["anon", "host"])
def test_schedule_says_not_scheduled_for_a_match_without_a_time(
    client_for, public_tournament, stage, role
):
    MatchFactory(stage=stage, code="NS-1")
    MatchFactory(
        stage=stage,
        code="SC-1",
        scheduled_start=dt.datetime(2026, 6, 12, 9, tzinfo=dt.UTC),
        field=FieldFactory(tournament=public_tournament),
    )
    html = (
        client_for(role)
        .get(reverse("soccer:schedule", kwargs={"slug": public_tournament.slug}))
        .content.decode()
    )
    assert _status_cell(html, "NS-1") == "Not scheduled"
    assert _status_cell(html, "SC-1") == "Scheduled"
