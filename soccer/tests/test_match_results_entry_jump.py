"""Results entry: the jump-to-match resolver behind the results page's own field, and the popup it
opens."""

import json
import re

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory
from soccer.tests.match_results_entry_helpers import (
    _edit_url,
    _entry_row_url,
    _grid_url,
    _json_url,
    _score,
)
from soccer.tests.match_results_entry_helpers import match as match
from tests.facets import cases, facet

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


# A GET to the resolver the grid's field POSTs to (old links).


def _jump_url(tournament):
    return reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})


def _jump(client, tournament, **params):
    return client.get(_jump_url(tournament), params)


def _message_texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def facet_jump_get_known_code_opens_match(scorer_client, tournament, match):
    response = _jump(scorer_client, tournament, code=f"  {match.code} ", next="/elsewhere/")

    assert response.status_code == 302
    assert response["Location"] == _edit_url(match)


def facet_jump_get_miss_returns_to_next_with_message(scorer_client, tournament, code, message):
    back = f"/t/{tournament.slug}/"
    response = _jump(scorer_client, tournament, code=code, next=back)

    assert response.status_code == 302
    assert response["Location"] == back
    assert _message_texts(response) == [message]


def facet_jump_get_miss_without_safe_next_falls_back_to_grid(scorer_client, tournament, params):
    response = _jump(scorer_client, tournament, code="NOPE#1:01", **params)

    assert response["Location"] == _grid_url(tournament)


def facet_jump_get_ignores_other_tournaments_matches(scorer_client, tournament):
    foreign = MatchFactory()

    response = _jump(scorer_client, tournament, code=foreign.code)

    assert response["Location"] == _grid_url(tournament)
    assert _message_texts(response) == [f"There is no match {foreign.code} in this tournament."]


def facet_jump_number_opens_the_match_whatever_league_it_is_in(scorer_client, tournament, stage):
    """Numbers are unique in the tournament (ID-1): no league is needed to read one."""
    ir_match = MatchFactory(stage=stage)
    other = LeagueFactory(tournament=tournament, abbrev="OTHER")
    other_match = MatchFactory(stage=StageFactory(league=other))
    assert ir_match.number != other_match.number

    assert _jump(scorer_client, tournament, code=str(ir_match.number))["Location"] == _edit_url(
        ir_match
    )
    assert _jump(scorer_client, tournament, code=f"#{other_match.number}")["Location"] == _edit_url(
        other_match
    )


def facet_jump_number_with_no_match_says_so(scorer_client, tournament, stage):
    MatchFactory(stage=stage)

    response = _jump(scorer_client, tournament, code="99")

    assert _message_texts(response) == ["There is no match 99 in this tournament."]


def facet_grid_keeps_its_own_field_and_it_opens_the_popup(scorer_client, tournament):
    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert f'data-popup-url="{_entry_row_url(tournament, "__CODE__")}"' in content
    assert 'id="mre-jump-code"' in content


def facet_entry_row_fragment_skips_the_page_shell_and_its_token_saves(scorer, match):
    client = Client(enforce_csrf_checks=True)
    client.force_login(scorer)

    with CaptureQueriesContext(connection) as queries:
        content = client.get(
            _entry_row_url(match.stage.league.tournament, match.code)
        ).content.decode()

    # The context processors, which load the shell's nav, look for pending toasts on every run.
    assert not [q["sql"] for q in queries if "core_pendingtoast" in q["sql"]]
    tokens = re.findall(r'name="csrfmiddlewaretoken" value="(\w+)"', content)
    assert len(tokens) == 2  # the score form and the referee-app form

    def save(**headers):
        return client.post(
            _json_url(match),
            data=json.dumps(_score(match, 2, 1)),
            content_type="application/json",
            headers=headers,
        )

    assert save().status_code == 403
    assert save(**{"X-CSRFToken": tokens[0]}).status_code == 200
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (2, 1)


@pytest.mark.django_db
def test_scenarios(request, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, tournament) as get:  # jump_get_known_code_opens_match
        facet_jump_get_known_code_opens_match(
            scorer_client=get("scorer_client"), tournament=tournament, match=get("match")
        )
    for p0 in cases(
        "code,message",
        [
            ("NOPE#1:01", "There is no match NOPE#1:01 in this tournament."),
            ("   ", "Enter a match number."),
        ],
    ):
        with facet(request, tournament) as get:  # jump_get_miss_returns_to_next_with_message
            facet_jump_get_miss_returns_to_next_with_message(
                scorer_client=get("scorer_client"), tournament=tournament, **p0
            )
    for p0 in cases("params", [{}, {"next": "https://evil.example/"}]):
        with facet(
            request, tournament
        ) as get:  # jump_get_miss_without_safe_next_falls_back_to_grid
            facet_jump_get_miss_without_safe_next_falls_back_to_grid(
                scorer_client=get("scorer_client"), tournament=tournament, **p0
            )
    with facet(request, tournament) as get:  # jump_get_ignores_other_tournaments_matches
        facet_jump_get_ignores_other_tournaments_matches(
            scorer_client=get("scorer_client"), tournament=tournament
        )
    with facet(request, tournament) as get:  # jump_number_opens_the_match_whatever_league_it_is_in
        facet_jump_number_opens_the_match_whatever_league_it_is_in(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # jump_number_with_no_match_says_so
        facet_jump_number_with_no_match_says_so(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # grid_keeps_its_own_field_and_it_opens_the_popup
        facet_grid_keeps_its_own_field_and_it_opens_the_popup(
            scorer_client=get("scorer_client"), tournament=tournament
        )
    with facet(
        request, tournament
    ) as get:  # entry_row_fragment_skips_the_page_shell_and_its_token_saves
        facet_entry_row_fragment_skips_the_page_shell_and_its_token_saves(
            scorer=get("scorer"), match=get("match")
        )
