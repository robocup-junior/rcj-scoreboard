"""Helpers shared between tests, moved out of ``test_notification_settings_view``."""

from django.urls import reverse


def post_reminders(client, tournament, **body):
    """Submit the version this level of the reminder editor showed."""
    url = reverse("tournament:setup_reminders", kwargs={"slug": tournament.slug})
    if "token" not in body and not body.get("preview"):
        scope = {"category": body["category"], "level": body["level"]}
        body["token"] = client.get(url, scope).json()["token"]
    return client.post(url, body, content_type="application/json")


VALID = {
    "reminders_enabled": "on",
    "changes_enabled": "on",
    "batch_minutes": "10",
}
