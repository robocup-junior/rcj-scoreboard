"""What archiving a tournament deletes of its enquiries (#692): the enquiries of the volunteers
who did not tick "Retain my data", and the mail sent to them, when the site switch
``archive_deletes_data`` is on (``core.retention_switch``).

An enquiry counts when it is linked to such a volunteer (``Enquiry.person``); one from a sender
who is no volunteer stays. The mail is what the volunteer mail log lists
(:func:`core.mail.volunteer_texts.volunteer_mail_log`) to them (``OutboundEmail.person``) and
the replies to their enquiries. Log mail that names no volunteer (from before the link) counts
by address: it is matched against the addresses of the tournament's current volunteers, the one
they applied with or their account's; such an address that a volunteer who ticked the box uses
too is left alone: the mail may be theirs. Mail of an application deleted before the archive
keeps its row, with its volunteer link cleared. The archive page lists the enquiries before;
:func:`core.teams.contact_retention.purge_kept_data` deletes them (when archiving, or later from
"Delete kept data"), under the tournament row lock, before it blanks the addresses this matching
reads.
"""

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django.db.models.functions import Lower

from core.activity.audit import REDACTED, audit_context, redact_to_email
from core.enquiries.models import Enquiry, EnquiryMessage
from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import volunteer_mail_log
from core.people.models import Person


def enquiries_to_delete(tournament):
    """The enquiries of ``tournament`` linked to a volunteer who did not tick "Retain my data"."""
    # Without person__isnull the outer join matches the enquiries of no volunteer too.
    return Enquiry.objects.filter(
        tournament=tournament, person__isnull=False, person__retain_data_at__isnull=True
    )


def _addresses(people) -> set[str]:
    return {
        address.lower()
        for row in people.values_list("email", "user__email")
        for address in row
        if address
    }


def mails_to_delete(tournament):
    """The volunteer mail of ``tournament`` to the volunteers who did not tick "Retain my
    data", and the replies to their enquiries."""
    people = Person.objects.filter(tournament=tournament)
    unretained = _addresses(people.filter(retain_data_at__isnull=True)) - _addresses(
        people.filter(retain_data_at__isnull=False)
    )
    # Mail that names its volunteer goes by that link, whatever address it went to; older mail
    # without one by the address.
    to_them = (
        volunteer_mail_log(tournament)
        .annotate(address=Lower("to_email"))
        .filter(
            Q(person__isnull=False, person__retain_data_at__isnull=True)
            | Q(person__isnull=True, address__in=unretained)
        )
        .order_by()
        .values("pk")
    )
    replies = EnquiryMessage.objects.filter(
        enquiry__in=enquiries_to_delete(tournament), outbound__isnull=False
    ).values("outbound")
    return OutboundEmail.objects.filter(Q(pk__in=to_them) | Q(pk__in=replies))


def lock_replies_for_archive(tournament) -> None:
    """Lock the enquiries that have a queued or sending reply. A sent reply locks its enquiry,
    then its mail (``record_sent_reply``), and the archive deletes enquiries after it drops the
    queued mail: call this before ``drop_queued_mail``, or the two deadlock."""
    list(
        Enquiry.objects.select_for_update()
        .filter(
            pk__in=EnquiryMessage.objects.filter(
                outbound__tournament=tournament, outbound__status__in=["queued", "sending"]
            ).values("enquiry_id")
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def delete_for_archive(tournament, actor=None) -> tuple[int, int]:
    """Delete what :func:`enquiries_to_delete` and :func:`mails_to_delete` name; returns how
    many enquiries and e-mails. The activity log keeps its entries about the e-mails without
    their label (subject and address) and without the address a dropped one logs; the
    enquiries' entries lose their label on delete
    (``audit_register(..., mask_label_on_delete=True)``). The caller checks the switch."""
    # The replies are found through the enquiries' messages, so read them before those go.
    mails = list(mails_to_delete(tournament).values_list("pk", flat=True))
    with audit_context(actor=actor, additional_data={"operation": "archive_purge"}):
        enquiries = enquiries_to_delete(tournament).delete()[1].get(Enquiry._meta.label, 0)
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(OutboundEmail), object_id__in=mails
        )
        for entry in entries.filter(changes__has_key="to_email"):
            LogEntry.objects.filter(pk=entry.pk).update(changes=redact_to_email(entry))
        entries.update(object_repr=REDACTED)
        deleted = OutboundEmail.objects.filter(pk__in=mails).delete()[1]
    return enquiries, deleted.get(OutboundEmail._meta.label, 0)
