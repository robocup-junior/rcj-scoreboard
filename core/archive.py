"""The tournament row lock, with the archive re-checked on the locked row (#213).

A view's archive check (``core.mixins.archive_lock``) runs at dispatch, before the
write. ``TournamentArchiveView`` flips ``is_archived`` under the tournament row lock,
so a writer that takes the same lock and re-reads ``is_archived`` on the locked row
sees every archive that committed after dispatch: it either refuses or holds the
archive off until the write commits.
"""

from core.models import Tournament

ARCHIVED_MESSAGE = "This tournament is archived and read-only, so that change was not saved."


class TournamentArchived(Exception):
    """The locked tournament row is archived: nothing may be written."""

    def __init__(self, tournament):
        self.tournament = tournament
        super().__init__(ARCHIVED_MESSAGE)


def lock_tournament(tournament_id) -> Tournament:
    """Row-lock the tournament for a write; raise ``TournamentArchived`` if it is archived.

    Call inside ``transaction.atomic()``: the lock lasts until that transaction ends.
    """
    tournament = Tournament.objects.select_for_update().get(pk=tournament_id)
    if tournament.is_archived:
        raise TournamentArchived(tournament)
    return tournament
