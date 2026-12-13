"""The tournament row lock, with the archive re-checked on the locked row (#213).

A view's archive check (``core.mixins.archive_lock``) runs at dispatch, before the
write. ``TournamentArchiveView`` flips ``is_archived`` under the tournament row lock,
so a writer that takes the same lock and re-reads ``is_archived`` on the locked row
sees every archive that committed after dispatch: it either refuses or holds the
archive off until the write commits.
"""

from functools import wraps

from django.db import transaction

from core.models import Tournament

ARCHIVED_MESSAGE = "This tournament is archived and read-only, so that change was not saved."


class TournamentArchived(Exception):
    """The locked tournament row is archived: nothing may be written."""

    def __init__(self, tournament):
        self.tournament = tournament
        super().__init__(ARCHIVED_MESSAGE)


def lock_tournament(tournament_id, *, refuse_archived=True) -> Tournament:
    """Row-lock the tournament for a write; raise ``TournamentArchived`` if it is archived.

    Call inside ``transaction.atomic()``: the lock lasts until that transaction ends.
    ``refuse_archived=False`` is for a caller that decides itself what an archived tournament
    takes (the Django admin, where site admins may change one; a volunteer withdrawing a
    consent answer): its writes still serialise on the lock.
    """
    tournament = Tournament.objects.select_for_update().get(pk=tournament_id)
    if refuse_archived and tournament.is_archived:
        raise TournamentArchived(tournament)
    return tournament


def locks_tournament(method):
    """Decorator for a view's ``post``: run it in a transaction that starts with the tournament
    row lock, so an archive that committed after dispatch's check refuses the write
    (``TournamentArchived``, answered 423 by the view mixins) and none can land mid-write."""

    @wraps(method)
    def wrapper(self, request, *args, **kwargs):
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            return method(self, request, *args, **kwargs)

    return wrapper
