"""The referee import's confirm without following its redirect (to the referee list or the
upload page), for the confirms whose answer a test does not read."""

from core.tests.referee_import_views_helpers import _stash_key, _url


def _commit(client, tournament, **data):
    """Like ``_confirm`` of ``referee_import_views_helpers``, but the redirect is not followed."""
    stash = client.session.get(_stash_key(tournament)) or {}
    data.setdefault("preview_id", stash.get("preview_id", ""))
    return client.post(_url("referee_import_confirm", tournament), data)
