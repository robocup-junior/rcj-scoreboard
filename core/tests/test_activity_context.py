"""Context-aware categories and involvement of Activity entries (#399, 2026-10-29)."""

import json

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from inspection.tests import factories as isf
from soccer.tests import factories as sf
from soccer.tests.referee_api_helpers import mint_scorer_token

pytestmark = pytest.mark.django_db

CREATE, UPDATE = LogEntry.Action.CREATE, LogEntry.Action.UPDATE


def _entries(obj, action=None):
    qs = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(obj), object_pk=str(obj.pk)
    )
    return qs.filter(action=action) if action is not None else qs


def _latest(obj, action=None):
    return _entries(obj, action).latest("id").additional_data


# --- Robots ------------------------------------------------------------------------------


def test_the_referee_api_marks_what_it_writes_as_gameplay_for_the_match(client):
    match = sf.MatchFactory()
    isf.LeagueInspectionFactory(league=match.stage.league, robots_per_team=2)
    robot = isf.RobotFactory(team=match.home_team, number=1)
    module = sf.ModuleFactory(
        tournament=match.stage.league.tournament, robot=robot, mac_address="A1:B2:C3:D4:E5:01"
    )
    token, raw, _ = mint_scorer_token(match)
    response = client.post(
        reverse("soccer_api:match_result"),
        data={
            "home_goals": 1,
            "away_goals": 0,
            "version": match.version,
            "idempotency_key": "k",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "A1:B2:C3:D4:E5:02", "connected": True}],
                "away": [],
            },
        },
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert response.status_code == 200
    module_data = _latest(module, UPDATE)
    assert module_data["category"] == "setup"
    assert module_data["involves"]["match_id"] == match.pk
    assert module_data["involves"]["team_ids"] == [match.home_team_id]

    # The result line names the link that submitted it, never the secret or the issuer.
    result = _latest(match, UPDATE)
    assert result["involves"]["link_ids"] == [token.pk]
    assert "user_ids" not in result["involves"]
    assert raw not in str(result)


def test_a_web_result_names_the_submitting_account(scorer_client, scorer, stage):
    match = sf.MatchFactory(stage=stage)
    url = reverse(
        "soccer:match_result_json",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    scorer_client.post(
        url,
        json.dumps({"home_goals": 1, "away_goals": 0, "version": match.version}),
        content_type="application/json",
    )
    involves = _latest(match, UPDATE)["involves"]
    assert involves["user_ids"] == [scorer.pk]
    assert "link_ids" not in involves
