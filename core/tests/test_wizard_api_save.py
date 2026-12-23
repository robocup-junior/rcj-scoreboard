"""Real reminder and permission controls for the wizard save boundary."""

import json

import pytest
from django.urls import reverse

from core.setup import wizard
from core.tests.notification_settings_helpers import post_reminders
from core.tests.tournament_views_helpers import _update_payload
from core.tests.wizard_navigation_save_helpers import Forms

pytestmark = pytest.mark.django_db


def test_real_reminder_scope_save_then_continue_and_finish_retains_rule(
    host_client, scorer, tournament, league
):
    """Slow: the save, Continue and Finish moves of the wizard with real pages."""

    from django.test import Client

    from core.models import ReminderRule

    # An unauthorized API and background save cannot advance.
    client = Client()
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

    wizard.go(tournament, wizard.Position("remind"))
    response = post_reminders(
        host_client,
        tournament,
        category="match",
        level=f"l:teams:{league.pk}",
        verb="replace",
        rows=[{"before": 23}],
    )
    assert response.status_code == 200
    assert ReminderRule.objects.get(
        tournament=tournament, league=league, category="match"
    ).reminders == [{"before": 23}]
    continued = host_client.post(
        reverse("tournament:setup_move", kwargs={"slug": tournament.slug}),
        {"action": "continue", "step": "remind"},
    )
    assert continued.status_code == 302
    tournament.refresh_from_db()
    assert wizard.status(tournament, "remind") == wizard.DONE
    assert wizard.position(tournament).step == "modules"
    assert not tournament.setup_wizard.get("closed", False)
    page = host_client.get(continued.url)
    assert page.status_code == 200
    finish = next(
        form
        for form in Forms(page.content.decode()).forms
        if form["inputs"].get("action") == "finish"
    )
    assert host_client.post(finish["attrs"]["action"], finish["inputs"]).status_code == 302
    tournament.refresh_from_db()
    assert wizard.status(tournament, "modules") == wizard.DONE
    assert tournament.setup_wizard["closed"] is True
    assert ReminderRule.objects.get(
        tournament=tournament, league=league, category="match"
    ).reminders == [{"before": 23}]
