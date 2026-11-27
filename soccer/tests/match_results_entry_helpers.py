"""Shared URLs, submit helpers and the match fixture for the results-entry tests."""

import json

import pytest
from django.urls import reverse

from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes


def _grid_url(tournament):
    return reverse("soccer:results_entry", kwargs={"slug": tournament.slug})


def _json_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_result_json", kwargs={"slug": slug, "number": match.number})


def _edit_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_edit", kwargs={"slug": slug, "number": match.number})


def _post(client, match, body):
    return client.post(_json_url(match), data=json.dumps(body), content_type="application/json")


def _score(match, home=1, away=0, **extra):
    return {"home_goals": home, "away_goals": away, "version": match.version, **extra}


def _update(match, **fields):
    """Test data the audit guard should not expect a log entry for."""
    with unlogged_writes("test data: a match in the state under test"):
        Match.objects.filter(pk=match.pk).update(**fields)


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _entry_row_url(tournament, code):
    return reverse("soccer:match_entry_row", kwargs={"slug": tournament.slug, "ref": code})
