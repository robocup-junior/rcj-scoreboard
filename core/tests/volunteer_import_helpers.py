"""Confirm posts for the volunteer import, carrying the preview id a real page would."""

from django.urls import reverse


def _stash_key(tournament):
    return f"people_import:{tournament.pk}"


def post_confirm(client, tournament, data=None, **extra):
    """POST the confirm form for the preview currently stashed in ``client``'s session."""
    stash = client.session.get(_stash_key(tournament)) or {}
    payload = {"preview_id": stash.get("preview_id", ""), **(data or {})}
    url = reverse("tournament:people_import_confirm", kwargs={"slug": tournament.slug})
    return client.post(url, payload, **extra)
