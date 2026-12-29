"""Results entry: the Ctrl+K row fragment, its popup and rows a save unlocks."""

import datetime as dt
import json
import re

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from core.tests.factories import LeagueFactory, StageFactory
from soccer.models import Match
from soccer.services.match_writes import (
    resolve_downstream_placeholders_best_effort,
)
from soccer.tests.factories import MatchFactory
from soccer.tests.match_results_entry_helpers import (
    _edit_url,
    _entry_row_url,
    _json_url,
    _post,
    _score,
    _update,
)
from soccer.tests.match_results_entry_helpers import match as match
from tests.facets import facet, patched

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


# Ctrl+K popup: the row fragment endpoint, the dialog in the base template and the JS contract.


def _row(client, match):
    return client.get(_entry_row_url(match.stage.league.tournament, match.code))


def facet_entry_row_fragment_for_an_enterable_match(scorer_client, match):
    response = _row(scorer_client, match)
    content = response.content.decode()

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert "<html" not in content  # a fragment, not a page
    assert f'data-code="{match.code}"' in content
    assert f'data-submit-url="{_json_url(match)}"' in content
    assert 'name="home_goals"' in content and 'name="away_goals"' in content
    assert "To score" in content
    # Its referee-app form gets its own id: the page behind may carry the same row.
    assert f'id="popup-refapp-{match.code}"' in content
    assert f'form="popup-refapp-{match.code}"' in content
    assert f'id="refapp-{match.code}"' not in content


def facet_entry_row_fragment_skips_the_page_shell_and_its_token_saves(scorer, match):
    client = Client(enforce_csrf_checks=True)
    client.force_login(scorer)

    with CaptureQueriesContext(connection) as queries:
        content = _row(client, match).content.decode()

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


def facet_entry_row_fragment_for_a_scored_match(scorer_client, match):
    _update(match, status=Match.Status.COMPLETED, home_goals=4, away_goals=2)

    content = _row(scorer_client, match).content.decode()

    assert "4\u20132" in content and "Completed" in content
    assert f'href="{_edit_url(match)}"' in content
    assert "data-submit-url" not in content
    assert 'name="home_goals"' not in content


def facet_entry_row_fragment_for_a_match_waiting_for_teams(scorer_client, match):
    _update(
        match,
        home_team=None,
        away_team=None,
        home_placeholder="Winner A",
        away_placeholder="Winner B",
    )

    content = _row(scorer_client, match).content.decode()

    assert "Waiting for teams" in content and "Winner A" in content
    assert "data-submit-url" not in content


def facet_entry_row_fragment_is_read_only_on_an_archived_tournament(
    scorer_client, tournament, match
):
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])

    response = _row(scorer_client, match)
    content = response.content.decode()

    assert response.status_code == 200
    assert "Archived" in content
    assert "data-submit-url" not in content
    assert 'name="home_goals"' not in content
    assert "popup-refapp" not in content


def facet_entry_row_fragment_404s_for_unknown_and_foreign_codes(scorer_client, tournament, match):
    from core.tests.factories import TournamentFactory

    foreign_stage = StageFactory(league=LeagueFactory(tournament=TournamentFactory()))
    foreign = MatchFactory(stage=foreign_stage)

    assert scorer_client.get(_entry_row_url(tournament, "NOPE#1:01")).status_code == 404
    assert scorer_client.get(_entry_row_url(tournament, foreign.code)).status_code == 404


def facet_entry_row_fragment_is_get_only_and_writes_nothing(scorer_client, tournament, match):
    response = scorer_client.post(_entry_row_url(tournament, match.code))

    assert response.status_code == 405
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def facet_popup_dialog_is_in_the_base_for_scorers_only(scorer_client, client_for, tournament):
    page = scorer_client.get(f"/t/{tournament.slug}/").content.decode()

    assert '<dialog id="match-popup"' in page
    assert 'aria-labelledby="match-popup-title"' in page
    assert 'id="match-popup-title"' in page
    # Tab order: the body (home, away, Save) comes before the close button.
    assert page.index('id="match-popup-body"') < page.index("data-popup-close")
    assert page.count("js/match_results_entry.js") == 1
    assert page.count("js/match_stepper.js") == 1
    viewer = client_for("viewer").get(f"/t/{tournament.slug}/")
    assert "match-popup" not in viewer.content.decode()


# Matches made playable by a save ("unlocked"): the final gets its teams.


@pytest.fixture
def semis_and_final(stage):
    sf1 = MatchFactory(stage=stage)
    sf2 = MatchFactory(stage=stage)
    final = MatchFactory(
        stage=stage,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {sf1.code}",
        away_placeholder=f"Winner of {sf2.code}",
    )
    return sf1, sf2, final


def facet_json_reports_the_final_unlocked_by_the_second_semi_only(scorer_client, semis_and_final):
    sf1, sf2, final = semis_and_final

    first = _post(scorer_client, sf1, _score(sf1, 2, 0)).json()
    second = _post(scorer_client, sf2, _score(sf2, 1, 0)).json()

    assert first["unlocked"] == []
    assert second["unlocked"] == [final.code]
    final.refresh_from_db()
    assert final.home_team_id and final.away_team_id


def facet_json_unlocked_leaves_out_leagues_the_user_cannot_enter(
    scorer_client, semis_and_final, monkeypatch
):
    sf1, sf2, _final = semis_and_final
    _post(scorer_client, sf1, _score(sf1, 2, 0))
    monkeypatch.setattr(
        "soccer.views.results_entry.leagues_for",
        lambda *a, **k: type(sf1.stage.league).objects.none(),
    )

    body = _post(scorer_client, sf2, _score(sf2, 1, 0)).json()

    assert body["ok"] is True
    assert body["unlocked"] == []


def facet_json_unlocked_is_empty_for_a_match_that_feeds_nothing(scorer_client, match):
    assert _post(scorer_client, match, _score(match, 1, 0)).json()["unlocked"] == []


def facet_propagation_unlocked_argument_is_optional_and_filled_on_success(scorer, semis_and_final):
    sf1, sf2, final = semis_and_final
    for sf in (sf1, sf2):
        _update(sf, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        sf.refresh_from_db()
    resolve_downstream_placeholders_best_effort(
        sf1, actor=scorer, expected_feeder_version=sf1.version
    )
    unlocked = []

    assert resolve_downstream_placeholders_best_effort(
        sf2, actor=scorer, expected_feeder_version=sf2.version, unlocked=unlocked
    )
    assert unlocked == [final.code]
    # Re-running changes nothing, so nothing is unlocked again.
    again = []
    resolve_downstream_placeholders_best_effort(
        sf2, actor=scorer, expected_feeder_version=sf2.version, unlocked=again
    )
    assert again == []


def facet_propagation_failure_reports_nothing_unlocked(scorer, semis_and_final, monkeypatch):
    sf1, _sf2, _final = semis_and_final
    _update(sf1, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
    sf1.refresh_from_db()

    def boom(*args, unlocked=None, **kwargs):
        unlocked.append("X")
        raise RuntimeError("x")

    monkeypatch.setattr("soccer.services.match_writes.resolve_downstream_placeholders", boom)
    unlocked = []

    assert not resolve_downstream_placeholders_best_effort(
        sf1, actor=scorer, expected_feeder_version=sf1.version, unlocked=unlocked
    )
    assert unlocked == []


def facet_unlocked_final_row_becomes_enterable_in_the_fragment(scorer_client, semis_and_final):
    sf1, sf2, final = semis_and_final
    assert "Waiting for teams" in _row(scorer_client, final).content.decode()
    _post(scorer_client, sf1, _score(sf1, 2, 0))
    _post(scorer_client, sf2, _score(sf2, 1, 0))

    content = _row(scorer_client, final).content.decode()

    assert f'data-submit-url="{_json_url(final)}"' in content
    assert "To score" in content


def facet_json_stores_the_device_time_and_ignores_a_bad_one(scorer_client, scorer, match):
    stamp = "2026-11-03T14:05:09+01:00"
    assert _post(scorer_client, match, _score(match, device_submitted_at=stamp)).status_code == 200
    match.refresh_from_db()
    assert match.device_submitted_at == dt.datetime(2026, 11, 3, 13, 5, 9, tzinfo=dt.UTC)


def facet_json_ignores_a_device_time_without_offset(scorer_client, scorer, match):
    body = _score(match, device_submitted_at="2026-11-03T14:05:09")
    assert _post(scorer_client, match, body).status_code == 200
    match.refresh_from_db()
    assert match.device_submitted_at is None


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request) as get:  # entry_row_fragment_for_an_enterable_match
        facet_entry_row_fragment_for_an_enterable_match(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(request) as get:  # entry_row_fragment_skips_the_page_shell_and_its_token_saves
        facet_entry_row_fragment_skips_the_page_shell_and_its_token_saves(
            scorer=get("scorer"), match=get("match")
        )
    with facet(request) as get:  # entry_row_fragment_for_a_scored_match
        facet_entry_row_fragment_for_a_scored_match(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(request) as get:  # entry_row_fragment_for_a_match_waiting_for_teams
        facet_entry_row_fragment_for_a_match_waiting_for_teams(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(request) as get:  # entry_row_fragment_is_read_only_on_an_archived_tournament
        facet_entry_row_fragment_is_read_only_on_an_archived_tournament(
            scorer_client=get("scorer_client"), tournament=get("tournament"), match=get("match")
        )
    with facet(request) as get:  # entry_row_fragment_404s_for_unknown_and_foreign_codes
        facet_entry_row_fragment_404s_for_unknown_and_foreign_codes(
            scorer_client=get("scorer_client"), tournament=get("tournament"), match=get("match")
        )
    with facet(request) as get:  # entry_row_fragment_is_get_only_and_writes_nothing
        facet_entry_row_fragment_is_get_only_and_writes_nothing(
            scorer_client=get("scorer_client"), tournament=get("tournament"), match=get("match")
        )
    with facet(request) as get:  # popup_dialog_is_in_the_base_for_scorers_only
        facet_popup_dialog_is_in_the_base_for_scorers_only(
            scorer_client=get("scorer_client"),
            client_for=get("client_for"),
            tournament=get("tournament"),
        )
    with facet(request) as get:  # json_reports_the_final_unlocked_by_the_second_semi_only
        facet_json_reports_the_final_unlocked_by_the_second_semi_only(
            scorer_client=get("scorer_client"), semis_and_final=get("semis_and_final")
        )
    with (
        facet(request) as get,
        patched() as p,
    ):  # json_unlocked_leaves_out_leagues_the_user_cannot_enter
        facet_json_unlocked_leaves_out_leagues_the_user_cannot_enter(
            scorer_client=get("scorer_client"),
            semis_and_final=get("semis_and_final"),
            monkeypatch=p.monkeypatch,
        )
    with facet(request) as get:  # json_unlocked_is_empty_for_a_match_that_feeds_nothing
        facet_json_unlocked_is_empty_for_a_match_that_feeds_nothing(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(request) as get:  # propagation_unlocked_argument_is_optional_and_filled_on_success
        facet_propagation_unlocked_argument_is_optional_and_filled_on_success(
            scorer=get("scorer"), semis_and_final=get("semis_and_final")
        )
    with (
        facet(request) as get,
        patched() as p,
    ):  # propagation_failure_reports_nothing_unlocked
        facet_propagation_failure_reports_nothing_unlocked(
            scorer=get("scorer"),
            semis_and_final=get("semis_and_final"),
            monkeypatch=p.monkeypatch,
        )
    with facet(request) as get:  # unlocked_final_row_becomes_enterable_in_the_fragment
        facet_unlocked_final_row_becomes_enterable_in_the_fragment(
            scorer_client=get("scorer_client"), semis_and_final=get("semis_and_final")
        )
    with facet(request) as get:  # json_stores_the_device_time_and_ignores_a_bad_one
        facet_json_stores_the_device_time_and_ignores_a_bad_one(
            scorer_client=get("scorer_client"), scorer=get("scorer"), match=get("match")
        )
    with facet(request) as get:  # json_ignores_a_device_time_without_offset
        facet_json_ignores_a_device_time_without_offset(
            scorer_client=get("scorer_client"), scorer=get("scorer"), match=get("match")
        )
