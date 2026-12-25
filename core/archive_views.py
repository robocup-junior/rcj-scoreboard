"""View side of ``core.archive``: POSTs that run under the tournament row lock (#213)."""

from core.archive import locks_tournament


class TournamentLockedPostMixin:
    """POST runs under the tournament row lock (``core.archive.lock_tournament``).

    Dispatch's ``archive_lock`` check runs before the lock, so an archive that commits
    in between is only seen on the locked row: the view's gate (``core.mixins``) still answers
    423, nothing written.

    A view that writes in its own ``post`` would shadow this mixin; it names that method
    ``locked_post`` instead and this mixin calls it under the lock.
    """

    @locks_tournament
    def post(self, request, *args, **kwargs):
        handler = getattr(self, "locked_post", None) or super().post
        return handler(request, *args, **kwargs)
