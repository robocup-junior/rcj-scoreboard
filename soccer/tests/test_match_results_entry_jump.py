"""Results entry: the jump-to-match resolver, the top-bar Jump box and the grid's own popup field."""

import json
import re

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory
from core.web.nav import jump_target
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
from tests.helpers import get_home

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


# Top-bar "Jump to…" box: a GET to the same resolver the grid's jump field POSTs to.


def _jump_url(tournament):
    return reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})


def _result_url(match):
    return _edit_url(match) + "#result"


def _jump(client, tournament, **params):
    return client.get(_jump_url(tournament), params)


def _message_texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def facet_jump_get_known_code_opens_match(scorer_client, tournament, match):
    response = _jump(scorer_client, tournament, code=f"  {match.code} ", next="/elsewhere/")

    assert response.status_code == 302
    assert response["Location"] == _result_url(match)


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

    assert _jump(scorer_client, tournament, code=str(ir_match.number))["Location"] == _result_url(
        ir_match
    )
    assert _jump(scorer_client, tournament, code=f"#{other_match.number}")[
        "Location"
    ] == _result_url(other_match)


def facet_jump_number_with_no_match_says_so(scorer_client, tournament, stage):
    MatchFactory(stage=stage)

    response = _jump(scorer_client, tournament, code="99")

    assert _message_texts(response) == ["There is no match 99 in this tournament."]


def _topbar_of(response):
    return _topbar_of_content(response.content.decode())


def _topbar_of_content(content):
    return content.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]


def _topbar(client, url):
    return _topbar_of(client.get(url))


def facet_topbar_jump_form_for_scorers_in_a_tournament(scorer_client, tournament):
    dashboard = f"/t/{tournament.slug}/"
    topbar = _topbar(scorer_client, dashboard)

    assert f'action="{_jump_url(tournament)}"' in topbar
    assert 'method="get"' in topbar
    assert 'name="code"' in topbar
    assert f'name="next" value="{dashboard}"' in topbar
    assert 'aria-label="Match number"' in topbar
    assert "coming soon" not in topbar


def facet_topbar_jump_skips_next_on_a_post_rendered_page(host_client, tournament, league):
    # A page re-rendered by a POST may sit on a POST-only URL; a miss goes to the grid.
    url = reverse("tournament:locations_add", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {"group": "", "count": ""})  # nothing to add: shown again
    topbar = _topbar_of(response)

    assert response.status_code == 400
    assert f'action="{_jump_url(tournament)}"' in topbar
    assert 'name="next"' not in topbar


def facet_topbar_jump_hidden_outside_a_tournament(scorer_client, tournament):
    topbar = _topbar_of(get_home(scorer_client))

    assert "kbar" not in topbar
    assert "Jump to" not in topbar


# ``viewer`` exercises the scorer gate; ``anon`` is a sanity check (never saw the box).
def facet_topbar_jump_hidden_for_non_scorers(client_for, public_tournament, role):
    topbar = _topbar(client_for(role), f"/t/{public_tournament.slug}/")

    assert "kbar" not in topbar
    assert _jump_url(public_tournament) not in topbar


def facet_grid_has_the_topbar_box_and_its_own_field_and_only_the_field_opens_the_popup(
    scorer_client, tournament
):
    # The top-bar box is hidden on phones, so the page keeps its own field, which opens the popup.
    # The top-bar box submits to the jump URL, which goes to the match page.
    topbar = _topbar(scorer_client, _grid_url(tournament))
    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert "kbar" in topbar
    assert "data-kbar-input" in topbar
    template = _entry_row_url(tournament, "__CODE__")
    assert f'action="{_jump_url(tournament)}"' in topbar
    assert "data-popup-url" not in topbar
    assert content.count(f'data-popup-url="{template}"') == 1  # the in-page field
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


def facet_jump_opens_the_judge_screen_for_the_run_type(host_client, tournament, kind):
    from rescue.tests.factories import RescueRunFactory
    from rescue.tests.views_helpers import _judge_url, _run_stage

    stage = _run_stage(tournament, stage_type=kind)
    run = RescueRunFactory(stage=stage, **({"map": None} if kind == "simulation" else {}))
    response = _jump(host_client, tournament, code=f"#{run.number}")
    assert response["Location"] == _judge_url(stage, run)


@pytest.mark.parametrize(
    ("matches", "runs", "target"),
    [(True, False, "match"), (False, True, "run"), (True, True, "match or run")],
)
def test_the_jump_box_names_what_it_finds(matches, runs, target):
    assert jump_target(matches=matches, runs=runs) == target


def facet_judge_can_only_jump_to_their_own_runs(client, tournament, stage, field):
    from rescue.models import RunPerson
    from rescue.tests.factories import RescueRunFactory
    from rescue.tests.views_helpers import _judge_url, _run_stage, _staff

    judge = _staff(tournament, "rescue.judge")
    rescue = _run_stage(tournament)
    seated, other = RescueRunFactory.create_batch(2, stage=rescue)
    RunPerson.objects.create(run=seated, user=judge)
    match = MatchFactory(stage=stage)
    client.force_login(judge)

    def jump_to(run):
        return _jump(client, tournament, code=str(getattr(run, field)).lower())["Location"]

    assert jump_to(seated) == _judge_url(rescue, seated)
    dashboard = reverse("tournament:dashboard", args=[tournament.slug])
    assert jump_to(other) == dashboard
    assert _jump(client, tournament, code=match.number)["Location"] == dashboard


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
    with facet(request, tournament) as get:  # topbar_jump_form_for_scorers_in_a_tournament
        facet_topbar_jump_form_for_scorers_in_a_tournament(
            scorer_client=get("scorer_client"), tournament=tournament
        )
    with facet(request, tournament) as get:  # topbar_jump_skips_next_on_a_post_rendered_page
        facet_topbar_jump_skips_next_on_a_post_rendered_page(
            host_client=get("host_client"), tournament=tournament, league=get("league")
        )
    with facet(request, tournament) as get:  # topbar_jump_hidden_outside_a_tournament
        facet_topbar_jump_hidden_outside_a_tournament(
            scorer_client=get("scorer_client"), tournament=tournament
        )
    for p0 in cases("role", ["viewer", "anon"]):
        with facet(request, tournament) as get:  # topbar_jump_hidden_for_non_scorers
            facet_topbar_jump_hidden_for_non_scorers(
                client_for=get("client_for"), public_tournament=get("public_tournament"), **p0
            )
    with facet(
        request, tournament
    ) as get:  # grid_has_the_topbar_box_and_its_own_field_and_only_the_field_opens_the_popup
        facet_grid_has_the_topbar_box_and_its_own_field_and_only_the_field_opens_the_popup(
            scorer_client=get("scorer_client"), tournament=tournament
        )
    with facet(
        request, tournament
    ) as get:  # entry_row_fragment_skips_the_page_shell_and_its_token_saves
        facet_entry_row_fragment_skips_the_page_shell_and_its_token_saves(
            scorer=get("scorer"), match=get("match")
        )
    for p0 in cases("kind", ["line", "maze", "simulation"]):
        with facet(request, tournament) as get:  # jump_opens_the_judge_screen_for_the_run_type
            facet_jump_opens_the_judge_screen_for_the_run_type(
                host_client=get("host_client"), tournament=tournament, **p0
            )
    for p0 in cases("field", ["number", "code"]):
        with facet(request, tournament) as get:  # judge_can_only_jump_to_their_own_runs
            facet_judge_can_only_jump_to_their_own_runs(
                client=get("client"), tournament=tournament, stage=get("stage"), **p0
            )
