"""Real reminder and permission controls for the wizard save boundary."""

import json

import pytest
from django.urls import reverse

from core import wizard
from core.tests.test_tournament_views import _update_payload

pytestmark = pytest.mark.django_db


def test_real_reminder_scope_save_then_finish_retains_rule(host_client, tournament, league):
    from core.models import ReminderRule

    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("remind"))
    response = host_client.post(
        reverse("tournament:setup_reminders", kwargs={"slug": tournament.slug}),
        json.dumps(
            {
                "category": "match",
                "level": f"l:teams:{league.pk}",
                "verb": "replace",
                "rows": [{"before": 23}],
                "preview": False,
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert ReminderRule.objects.get(
        tournament=tournament, league=league, category="match"
    ).reminders == [{"before": 23}]
    finished = host_client.post(
        reverse("tournament:setup_move", kwargs={"slug": tournament.slug}), {"action": "finish"}
    )
    assert finished.status_code == 302
    tournament.refresh_from_db()
    assert wizard.status(tournament, "remind") == wizard.DONE


def test_real_unauthorized_api_and_background_save_cannot_advance(client, scorer, tournament):
    client.force_login(scorer)
    wizard.enable(tournament)
    response = client.post(
        reverse("tournament:setup_reminders", kwargs={"slug": tournament.slug}),
        json.dumps({"category": "match", "level": "everyone", "verb": "replace", "rows": []}),
        content_type="application/json",
    )
    assert response.status_code == 403
    response = client.post(
        reverse("tournament:edit", kwargs={"slug": tournament.slug}),
        _update_payload(tournament, slug="not-authorized"),
        HTTP_X_REQUESTED_WITH="wizard",
    )
    assert response.status_code == 403
    assert "X-Wizard-Move" not in response
    tournament.refresh_from_db()
    assert tournament.slug != "not-authorized"
    assert wizard.position(tournament).step == "basics"
