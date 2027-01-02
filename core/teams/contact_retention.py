"""Team contacts' Discord handle and phone are deleted on archive unless kept (#384).

Both the Archive page and the Django admin archive a tournament by calling
``archive_tournament`` under the tournament row lock (``core.archive.lock_tournament``),
so the purge and the ``is_archived`` flip commit together and no contact edit can slip in
between. The writes are normal saves: the audit log records that each value was cleared
(``[redacted]`` before, blank after) and who did it.

Archiving deletes personal data only while the site switch ``archive_deletes_data`` is on
(``core.retention_switch``, #692); "Delete kept data" on the Archive page runs the same
``purge_kept_data`` on a tournament archived while it was off.
"""

from typing import NamedTuple

from django.db.models import Q
from django.template.defaultfilters import pluralize
from django.utils.text import get_text_list

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.enquiries.retention import (
    delete_for_archive,
    enquiries_to_delete,
    lock_replies_for_archive,
    mails_to_delete,
)
from core.models import SiteSettings, TeamContact
from core.notifications.archive import (
    drop_queued_mail,
    followers_to_forget,
    forget_followers,
    forget_planner_state,
    planner_addresses,
)
from core.people.accommodation import proofs_to_delete
from core.people.rejection_notice import lock_rejection_notices_for_archive
from core.people.retention import blank_unretained_people, drafts_to_delete, people_to_blank

NOTHING_DELETED = "Deleting personal data is switched off, so nothing was deleted."


def contacts_to_purge(tournament):
    """Contacts whose Discord/phone an archive of ``tournament`` would delete."""
    return TeamContact.objects.filter(
        team__league__tournament=tournament, keep_after_archive=False
    ).exclude(discord_handle="", phone="")


def purge_unconsented_messaging(tournament, actor=None) -> int:
    """Clear handle, phone and consent of every contact that did not opt in to keep them.

    The caller holds the tournament row lock (``lock_tournament``) in its transaction.
    Returns the number of contacts that had a handle or phone cleared.
    """
    cleared = 0
    leftovers = TeamContact.objects.filter(
        Q(consent_at__isnull=False) | ~Q(discord_handle="") | ~Q(phone=""),
        team__league__tournament=tournament,
        keep_after_archive=False,
    ).select_related("team__league__tournament")
    with audit_context(actor=actor, additional_data={"operation": "archive_purge"}):
        for contact in leftovers:
            had_data = contact.has_messaging
            contact.discord_handle = ""
            contact.phone = ""
            contact.consent_at = None
            contact.consent_by = None
            contact.consent_source = ""
            contact.save()
            cleared += had_data
    return cleared


class Purged(NamedTuple):
    """What archiving removed (or, from ``kept_data``, would remove): contacts' Discord and
    phone, volunteers' personal details, the application drafts nobody sent, the proofs of
    travel, the addresses of visitors who followed teams, the enquiries of and e-mails to the
    volunteers who did not tick "Retain my data", and the addresses the schedule-mail planner
    keeps records for."""

    contacts: int = 0
    people: int = 0
    drafts: int = 0
    proofs: int = 0
    follows: int = 0
    enquiries: int = 0
    mails: int = 0
    planner: int = 0

    def listing(self) -> str:
        """The counted data as one phrase ("the Discord handles ... and 2 unsent application
        drafts"); empty when there is none."""
        said = []
        if self.contacts:
            said.append(
                "the Discord handles and phone numbers of"
                f" {self.contacts} team contact{pluralize(self.contacts)}"
            )
        if self.people:
            said.append(
                f"the personal details of {self.people} volunteer{pluralize(self.people)}"
                ' without "Retain my data"'
            )
        if self.drafts:
            said.append(f"{self.drafts} unsent application draft{pluralize(self.drafts)}")
        if self.proofs:
            said.append(f"the proof of travel of {self.proofs} volunteer{pluralize(self.proofs)}")
        if self.follows:
            said.append(
                f"the e-mail addresses of {self.follows} visitor{pluralize(self.follows)}"
                f" who follow{pluralize(self.follows, 's,')} teams"
            )
        if self.enquiries:
            said.append(
                f"{self.enquiries} enquir{pluralize(self.enquiries, 'y,ies')} from volunteers"
                ' without "Retain my data"'
            )
        if self.mails:
            said.append(
                f"{self.mails} e-mail{pluralize(self.mails)} sent to volunteers without"
                ' "Retain my data"'
            )
        if self.planner:
            said.append(
                "the schedule-mail records of"
                f" {self.planner} e-mail address{pluralize(self.planner, 'es')}"
            )
        return str(get_text_list(said, "and"))

    def summary(self) -> str:
        """What archiving removed, a sentence for each kind; empty when it removed nothing."""
        said = []
        if self.contacts:
            said.append(
                "Deleted the Discord handles and phone numbers of"
                f" {self.contacts} contact{pluralize(self.contacts)}."
            )
        if self.people:
            said.append(
                f"Blanked the personal details of {self.people} volunteer{pluralize(self.people)}"
                ' who did not tick "Retain my data".'
            )
        if self.drafts:
            said.append(f"Deleted {self.drafts} unsent application draft{pluralize(self.drafts)}.")
        if self.proofs:
            said.append(
                f"Deleted the proof of travel of {self.proofs} volunteer{pluralize(self.proofs)}."
            )
        if self.follows:
            said.append(
                f"Deleted the e-mail addresses of {self.follows}"
                f" visitor{pluralize(self.follows)} who followed teams."
            )
        if self.enquiries:
            said.append(
                f"Deleted {self.enquiries} enquir{pluralize(self.enquiries, 'y,ies')} from"
                ' volunteers who did not tick "Retain my data".'
            )
        if self.mails:
            said.append(
                f"Deleted {self.mails} e-mail{pluralize(self.mails)} sent to volunteers who did"
                ' not tick "Retain my data".'
            )
        if self.planner:
            said.append(
                "Deleted the schedule-mail records of"
                f" {self.planner} e-mail address{pluralize(self.planner, 'es')}."
            )
        return " ".join(said)


def kept_data(tournament) -> Purged:
    """What ``purge_kept_data`` would delete from ``tournament`` now."""
    return Purged(
        contacts_to_purge(tournament).count(),
        people_to_blank(tournament).count(),
        drafts_to_delete(tournament).count(),
        proofs_to_delete(tournament).count(),
        len(followers_to_forget(tournament)),
        enquiries_to_delete(tournament).count(),
        mails_to_delete(tournament).count(),
        planner_addresses(tournament),
    )


def purge_kept_data(tournament, actor=None) -> Purged | None:
    """Purge contacts, blank the volunteers who did not ask to be retained, delete the unsent
    application drafts and proofs of travel (``core.people.retention``), forget the
    visitors who followed teams and the planner's records (``core.notifications.archive``)
    and delete the enquiries of and mail to the volunteers not retained
    (``core.enquiries.retention``). Deletes nothing and returns ``None`` while deleting
    personal data is switched off: the one read of the switch, so a caller recording or
    reporting the outcome cannot disagree with it.

    The caller holds the tournament row lock (``lock_tournament``) in its transaction.
    """
    if not SiteSettings.deletes_data():
        return None
    contacts = purge_unconsented_messaging(tournament, actor)
    # Before the blanking: the mail is found by the addresses that it clears.
    enquiries, mails = delete_for_archive(tournament, actor)
    blanked = blank_unretained_people(tournament, actor)
    return Purged(
        contacts,
        *blanked,
        follows=forget_followers(tournament),
        enquiries=enquiries,
        mails=mails,
        planner=forget_planner_state(tournament),
    )


def may_still_hold(tournament, purged: Purged | None) -> bool:
    """``Tournament.archived_without_deletion`` for an archive whose ``purge_kept_data``
    returned ``purged``."""
    return purged is None or any(kept_data(tournament))


def clear_kept_flag(tournament) -> None:
    """Clear ``archived_without_deletion`` if nothing is left that ``purge_kept_data`` would
    delete. The caller holds the tournament row lock."""
    if tournament.archived_without_deletion and not any(kept_data(tournament)):
        tournament.archived_without_deletion = False
        tournament.save(update_fields=["archived_without_deletion", "updated_at"])


def flag_kept_data(tournament) -> None:
    """Set ``archived_without_deletion`` on an archived tournament that holds something
    ``purge_kept_data`` would delete: call after a write an archive still takes that can make
    such data (a volunteer withdrawing "Retain my data"). The caller holds the tournament row
    lock."""
    if (
        tournament.is_archived
        and not tournament.archived_without_deletion
        and any(kept_data(tournament))
    ):
        tournament.archived_without_deletion = True
        tournament.save(update_fields=["archived_without_deletion", "updated_at"])


def archive_tournament(tournament_id, *, actor=None, archived=True, refuse_archived=False):
    """Set ``is_archived`` under the tournament lock; archiving also drops the queued mail
    and runs ``purge_kept_data``.

    Returns ``(tournament, purged)``; ``purged`` counts nothing unless this call archived it,
    and is ``None`` when it archived with deleting personal data switched off.
    """
    tournament = lock_tournament(tournament_id, refuse_archived=refuse_archived)
    purged = Purged()
    # Read by callers that must act only when this call flipped the state.
    tournament.archive_changed = tournament.is_archived != archived
    if tournament.archive_changed:
        if archived:
            lock_rejection_notices_for_archive(tournament)
            lock_replies_for_archive(tournament)
            drop_queued_mail(tournament)
            purged = purge_kept_data(tournament, actor)
            tournament.archived_without_deletion = may_still_hold(tournament, purged)
        tournament.is_archived = archived
        tournament.save(update_fields=["is_archived", "archived_without_deletion", "updated_at"])
    return tournament, purged
