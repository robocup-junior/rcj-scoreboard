"""Shared URLs, submit helpers and the match fixture for the results-entry tests."""

from soccer.models import Match
from tests.audit_guard import unlogged_writes
from tests.helpers import post_json, url


def _grid_url(tournament):
    return url("soccer:results_entry", tournament)


def _json_url(match):
    return url("soccer:match_result_json", match)


def _edit_url(match):
    return url("soccer:match_edit", match)


def _post(client, match, body):
    return post_json(client, _json_url(match), body)


def _score(match, home=1, away=0, **extra):
    return {"home_goals": home, "away_goals": away, "version": match.version, **extra}


def _update(match, **fields):
    """Test data the audit guard should not expect a log entry for."""
    with unlogged_writes("test data: a match in the state under test"):
        Match.objects.filter(pk=match.pk).update(**fields)


def _entry_row_url(tournament, code):
    return url("soccer:match_entry_row", tournament, ref=code)
