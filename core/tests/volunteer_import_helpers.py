"""Confirm posts for the volunteer import, carrying the preview id a real page would."""

from django.urls import reverse

from core.views.people_import import _session_key_for


def post_confirm(client, tournament, data=None, **extra):
    """POST the confirm form for the preview currently stashed in ``client``'s session."""
    stash = client.session.get(_session_key_for(tournament)) or {}
    payload = {"preview_id": stash.get("preview_id", ""), **(data or {})}
    url = reverse("tournament:people_import_confirm", kwargs={"slug": tournament.slug})
    return client.post(url, payload, **extra)
