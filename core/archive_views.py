"""View side of ``core.archive``: POSTs that run under the tournament row lock (#213)."""

from django.db import transaction

from core.archive import TournamentArchived, lock_tournament
from core.mixins import archived_response


class TournamentLockedPostMixin:
    """POST runs under the tournament row lock (``core.archive.lock_tournament``).

    Dispatch's ``archive_lock`` check runs before the lock, so an archive that commits
    in between is only seen on the locked row: it still answers 423, nothing written.

    A view that writes in its own ``post`` would shadow this mixin; it names that method
    ``locked_post`` instead and this mixin calls it under the lock.
    """

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            try:
                self.tournament = lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            handler = getattr(self, "locked_post", None) or super().post
            return handler(request, *args, **kwargs)
