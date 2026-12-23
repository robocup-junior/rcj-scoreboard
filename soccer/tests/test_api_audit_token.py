import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_token_submission_stamps_via_token(client):
    match = MatchFactory()
    token, raw, scorer = mint_scorer_token(match)

    response = client.post(
        reverse("soccer_api:match_result"),
        data={
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
        },
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )

    assert response.status_code == 200
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("id")
    assert entry.additional_data["via_token"] == {"id": token.pk, "match": match.code}
    assert entry.additional_data["tournament_id"] == match.stage.league.tournament_id
    assert entry.actor == token.created_by == scorer
