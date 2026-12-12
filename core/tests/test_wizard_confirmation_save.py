"""Reminder edits survive the real settings confirmation returned during wizard navigation."""

import json

import pytest
from django.urls import reverse

from core.models import NotificationSettings, ReminderRule
from core.setup import wizard
from core.tests.notification_settings_helpers import VALID
from core.tests.wizard_navigation_save_helpers import Forms, run_js

pytestmark = pytest.mark.django_db


@pytest.fixture
def confirmation(host_client, tournament):
    NotificationSettings.objects.create(tournament=tournament, enabled=False)
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("remind"))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    page = host_client.get(url)
    navigation = next(
        f for f in Forms(page.content.decode()).forms if f["inputs"].get("action") == "continue"
    )
    response = host_client.post(url, {**VALID, "enabled": "on"}, HTTP_X_REQUESTED_WITH="wizard")
    assert response.status_code == 200
    assert "X-Wizard-Saved" not in response
    assert "Switch on notifications?" in response.content.decode()
    assert not NotificationSettings.objects.get(tournament=tournament).enabled
    return {
        "moveAttrs": navigation["attrs"],
        "action": navigation["inputs"]["action"],
        "confirmation": True,
        "confirmationHtml": response.content.decode(),
        "formAction": url,
        "formValues": VALID,
    }


def test_continue_saves_reminder_rows_before_settings_confirmation_replaces_document(confirmation):
    result = run_js(**confirmation, formDirty=True, reminderDirty=True)
    posts = [r for r in result["requests"] if r["method"] == "POST"]
    assert len(posts) == 2
    assert posts[0]["body"] == {
        "category": "match",
        "level": "everyone",
        "verb": "replace",
        "rows": [{"before": 23}],
        "preview": False,
    }
    assert posts[1]["body"] is None  # ordinary form POST follows the API save
    assert dict(posts[1]["fields"]) == {**VALID, "enabled": "on"}
    assert result["html"] == confirmation["confirmationHtml"]
    assert result["moves"] == []


def test_failed_reminder_save_never_posts_the_settings_form(confirmation):
    result = run_js(**confirmation, formDirty=True, reminderDirty=True, fail=True)
    posts = [r for r in result["requests"] if r["method"] == "POST"]
    assert len(posts) == 1
    assert posts[0]["body"]["rows"] == [{"before": 23}]
    assert result["error"] == "Refused"
    assert "html" not in result
    assert result["moves"] == []


def test_clean_reminders_leave_the_required_settings_confirmation_unchanged(confirmation):
    result = run_js(**confirmation, formDirty=True)
    assert len([r for r in result["requests"] if r["method"] == "POST"]) == 1
    assert result["html"] == confirmation["confirmationHtml"]
    assert result["moves"] == []


def test_real_saved_reminders_survive_confirmation_without_enabling_early(host_client, tournament):
    settings = NotificationSettings.objects.create(tournament=tournament, enabled=False)
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("remind"))
    response = host_client.post(
        reverse("tournament:setup_reminders", kwargs={"slug": tournament.slug}),
        json.dumps(
            {
                "category": "match",
                "level": "everyone",
                "verb": "replace",
                "rows": [{"before": 23}],
                "preview": False,
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 200
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {**VALID, "enabled": "on"}, HTTP_X_REQUESTED_WITH="wizard")
    assert response.status_code == 200
    settings.refresh_from_db()
    assert not settings.enabled
    rule = ReminderRule.objects.get(
        tournament=tournament, category="match", league=None, team=None, discipline=""
    )
    assert rule.reminders == [{"before": 23}]
    tournament.refresh_from_db()
    assert wizard.status(tournament, "remind") != wizard.DONE
    response = host_client.post(url, {**VALID, "enabled": "on", "confirm_enable": "0"})
    assert response.status_code == 302
    settings.refresh_from_db()
    assert settings.enabled
    rule.refresh_from_db()
    assert rule.reminders == [{"before": 23}]
