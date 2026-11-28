"""Results entry: the jump-to-match resolver and the top-bar Jump box."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory
from soccer.tests.match_results_entry_helpers import _edit_url, _entry_row_url, _grid_url
from soccer.tests.match_results_entry_helpers import match as match
from tests.helpers import assert_access, get_home

pytestmark = pytest.mark.django_db


# Top-bar "Jump to…" box: a GET to the same resolver the grid's jump field POSTs to.


def _jump_url(tournament):
    return reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})


def _jump(client, tournament, **params):
    return client.get(_jump_url(tournament), params)


def _message_texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def test_jump_get_access(client_for, tournament, match):
    url = f"{_jump_url(tournament)}?code={match.code}"
    assert_access(client_for, url, anon="login", viewer=404, scorer=302, host=302)
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    assert_access(client_for, url, anon="login", viewer=403, scorer=302)


def test_jump_get_known_code_opens_match(scorer_client, tournament, match):
    response = _jump(scorer_client, tournament, code=f"  {match.code} ", next="/elsewhere/")

    assert response.status_code == 302
    assert response["Location"] == _edit_url(match)


@pytest.mark.parametrize(
    "code,message",
    [
        ("NOPE#1:01", "There is no match NOPE#1:01 in this tournament."),
        ("   ", "Enter a match number."),
    ],
)
def test_jump_get_miss_returns_to_next_with_message(scorer_client, tournament, code, message):
    back = f"/t/{tournament.slug}/"
    response = _jump(scorer_client, tournament, code=code, next=back)

    assert response.status_code == 302
    assert response["Location"] == back
    assert _message_texts(response) == [message]


@pytest.mark.parametrize("params", [{}, {"next": "https://evil.example/"}])
def test_jump_get_miss_without_safe_next_falls_back_to_grid(scorer_client, tournament, params):
    response = _jump(scorer_client, tournament, code="NOPE#1:01", **params)

    assert response["Location"] == _grid_url(tournament)


def test_jump_get_ignores_other_tournaments_matches(scorer_client, tournament):
    foreign = MatchFactory()

    response = _jump(scorer_client, tournament, code=foreign.code)

    assert response["Location"] == _grid_url(tournament)
    assert _message_texts(response) == [f"There is no match {foreign.code} in this tournament."]


def test_jump_number_opens_the_match_whatever_league_it_is_in(scorer_client, tournament, stage):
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


def test_jump_number_with_no_match_says_so(scorer_client, tournament, stage):
    MatchFactory(stage=stage)

    response = _jump(scorer_client, tournament, code="99")

    assert _message_texts(response) == ["There is no match 99 in this tournament."]


def _topbar_of(response):
    return _topbar_of_content(response.content.decode())


def _topbar_of_content(content):
    return content.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]


def _topbar(client, url):
    return _topbar_of(client.get(url))


def test_topbar_jump_form_for_scorers_in_a_tournament(scorer_client, tournament):
    dashboard = f"/t/{tournament.slug}/"
    topbar = _topbar(scorer_client, dashboard)

    assert f'action="{_jump_url(tournament)}"' in topbar
    assert 'method="get"' in topbar
    assert 'name="code"' in topbar
    assert f'name="next" value="{dashboard}"' in topbar
    assert 'aria-label="Match number"' in topbar
    assert "coming soon" not in topbar


def test_topbar_jump_wires_the_ctrl_k_shortcut(scorer_client, tournament):
    # kbar.js focuses the input on Ctrl-K / Cmd-K and fills in the platform's hint.
    content = scorer_client.get(f"/t/{tournament.slug}/").content.decode()
    topbar = _topbar_of_content(content)

    assert "data-kbar-input" in topbar
    assert 'class="kbar-hint" data-kbar-hint hidden' in topbar
    assert "js/kbar.js" in content


def test_topbar_jump_skips_next_on_a_post_rendered_page(host_client, tournament, league):
    # A page re-rendered by a POST may sit on a POST-only URL; a miss goes to the grid.
    url = reverse("tournament:locations_add", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {"group": "", "count": ""})  # nothing to add: shown again
    topbar = _topbar_of(response)

    assert response.status_code == 400
    assert f'action="{_jump_url(tournament)}"' in topbar
    assert 'name="next"' not in topbar


def test_topbar_jump_hidden_outside_a_tournament(scorer_client, tournament):
    topbar = _topbar_of(get_home(scorer_client))

    assert "kbar" not in topbar
    assert "Jump to" not in topbar


# ``viewer`` exercises the scorer gate; ``anon`` is a sanity check (never saw the box).
@pytest.mark.parametrize("role", ["viewer", "anon"])
def test_topbar_jump_hidden_for_non_scorers(client_for, public_tournament, role):
    topbar = _topbar(client_for(role), f"/t/{public_tournament.slug}/")

    assert "kbar" not in topbar
    assert _jump_url(public_tournament) not in topbar


def test_grid_has_the_topbar_box_and_its_own_field_and_both_open_the_popup(
    scorer_client, tournament
):
    # The top-bar box is hidden on phones, so the page keeps its own field. Both open the popup.
    topbar = _topbar(scorer_client, _grid_url(tournament))
    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert "kbar" in topbar
    assert "data-kbar-input" in topbar
    template = _entry_row_url(tournament, "__CODE__")
    assert f'data-popup-url="{template}"' in topbar
    assert content.count(f'data-popup-url="{template}"') == 2  # top-bar box + in-page field
    assert 'id="mre-jump-code"' in content


def test_js_locked_row_is_not_reenabled_by_release():
    # No JS runner: pin the contract that a 409-locked row stays locked.
    # lockRow() flags the row and release() must honour the flag, otherwise Save
    # re-enables and re-posts the stale version.
    from pathlib import Path

    from django.conf import settings

    src = (Path(settings.BASE_DIR) / "static/js/match_results_entry.js").read_text()
    lock_body = src.split("function lockRow", 1)[1].split("\n  }\n", 1)[0]
    release_body = src.split("function release()", 1)[1].split("\n    }\n", 1)[0]
    assert 'row.dataset.locked = "1"' in lock_body
    assert 'row.dataset.locked === "1"' in release_body
    assert release_body.index('dataset.locked === "1"') < release_body.index("disabled = false")
