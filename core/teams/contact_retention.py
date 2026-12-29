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
from django.utils.text import get_text_list
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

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
from core.people.accommodation_archive import proofs_to_delete
from core.people.rejection_notice import lock_rejection_notices_for_archive
from core.people.retention import blank_unretained_people, drafts_to_delete, people_to_blank

NOTHING_DELETED = gettext_lazy("Deleting personal data is switched off, so nothing was deleted.")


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
                ngettext(
                    "the Discord handles and phone numbers of %(count)s team contact",
                    "the Discord handles and phone numbers of %(count)s team contacts",
                    self.contacts,
                )
                % {"count": self.contacts}
            )
        if self.people:
            said.append(
                ngettext(
                    'the personal details of %(count)s volunteer without "Retain my data"',
                    'the personal details of %(count)s volunteers without "Retain my data"',
                    self.people,
                )
                % {"count": self.people}
            )
        if self.drafts:
            said.append(
                ngettext(
                    "%(count)s unsent application draft",
                    "%(count)s unsent application drafts",
                    self.drafts,
                )
                % {"count": self.drafts}
            )
        if self.proofs:
            said.append(
                ngettext(
                    "the proof of travel of %(count)s volunteer",
                    "the proof of travel of %(count)s volunteers",
                    self.proofs,
                )
                % {"count": self.proofs}
            )
        if self.follows:
            said.append(
                ngettext(
                    "the e-mail addresses of %(count)s visitor who follows teams",
                    "the e-mail addresses of %(count)s visitors who follow teams",
                    self.follows,
                )
                % {"count": self.follows}
            )
        if self.enquiries:
            said.append(
                ngettext(
                    '%(count)s enquiry from volunteers without "Retain my data"',
                    '%(count)s enquiries from volunteers without "Retain my data"',
                    self.enquiries,
                )
                % {"count": self.enquiries}
            )
        if self.mails:
            said.append(
                ngettext(
                    '%(count)s e-mail sent to volunteers without "Retain my data"',
                    '%(count)s e-mails sent to volunteers without "Retain my data"',
                    self.mails,
                )
                % {"count": self.mails}
            )
        if self.planner:
            said.append(
                ngettext(
                    "the schedule-mail records of %(count)s e-mail address",
                    "the schedule-mail records of %(count)s e-mail addresses",
                    self.planner,
                )
                % {"count": self.planner}
            )
        return str(get_text_list(said, _("and")))

    def summary(self) -> str:
        """What archiving removed, a sentence for each kind; empty when it removed nothing."""
        said = []
        if self.contacts:
            said.append(
                ngettext(
                    "Deleted the Discord handles and phone numbers of %(count)s contact.",
                    "Deleted the Discord handles and phone numbers of %(count)s contacts.",
                    self.contacts,
                )
                % {"count": self.contacts}
            )
        if self.people:
            said.append(
                ngettext(
                    "Blanked the personal details of %(count)s volunteer"
                    ' who did not tick "Retain my data".',
                    "Blanked the personal details of %(count)s volunteers"
                    ' who did not tick "Retain my data".',
                    self.people,
                )
                % {"count": self.people}
            )
        if self.drafts:
            said.append(
                ngettext(
                    "Deleted %(count)s unsent application draft.",
                    "Deleted %(count)s unsent application drafts.",
                    self.drafts,
                )
                % {"count": self.drafts}
            )
        if self.proofs:
            said.append(
                ngettext(
                    "Deleted the proof of travel of %(count)s volunteer.",
                    "Deleted the proof of travel of %(count)s volunteers.",
                    self.proofs,
                )
                % {"count": self.proofs}
            )
        if self.follows:
            said.append(
                ngettext(
                    "Deleted the e-mail addresses of %(count)s visitor who followed teams.",
                    "Deleted the e-mail addresses of %(count)s visitors who followed teams.",
                    self.follows,
                )
                % {"count": self.follows}
            )
        if self.enquiries:
            said.append(
                ngettext(
                    'Deleted %(count)s enquiry from volunteers who did not tick "Retain my data".',
                    "Deleted %(count)s enquiries from volunteers"
                    ' who did not tick "Retain my data".',
                    self.enquiries,
                )
                % {"count": self.enquiries}
            )
        if self.mails:
            said.append(
                ngettext(
                    "Deleted %(count)s e-mail sent to volunteers"
                    ' who did not tick "Retain my data".',
                    "Deleted %(count)s e-mails sent to volunteers"
                    ' who did not tick "Retain my data".',
                    self.mails,
                )
                % {"count": self.mails}
            )
        if self.planner:
            said.append(
                ngettext(
                    "Deleted the schedule-mail records of %(count)s e-mail address.",
                    "Deleted the schedule-mail records of %(count)s e-mail addresses.",
                    self.planner,
                )
                % {"count": self.planner}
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
            tournament.archived_without_deletion = purged is None
        tournament.is_archived = archived
        tournament.save(update_fields=["is_archived", "archived_without_deletion", "updated_at"])
    return tournament, purged
