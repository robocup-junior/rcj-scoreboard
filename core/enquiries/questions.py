"""What someone asked a tournament, for their own pages (Ask a question, the volunteer page)."""

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.enquiries.models import Enquiry, EnquiryMessage
from core.people.checklist import step_label

ANSWERED = _("Answered")
WAITING_FOR_ANSWER = _("Waiting for an answer")
#: Done without a reply.
CLOSED = pgettext_lazy("question", "Closed")


def earlier_questions(tournament, user) -> list[dict]:
    """What ``user`` asked in ``tournament``, newest first, each with what the staff answered
    and whether it ``waits`` for an answer. Staff notes are never part of it."""
    asked = (
        Enquiry.objects.filter(tournament=tournament, asker=user)
        .order_by("-created_at", "-pk")
        .prefetch_related("messages")
    )
    rows = []
    for enquiry in asked:
        thread = [m for m in enquiry.messages.all() if m.kind != EnquiryMessage.Kind.NOTE]
        waits = enquiry.awaits_staff and not enquiry.is_done
        replied = any(m.kind == EnquiryMessage.Kind.REPLY for m in thread)
        rows.append(
            {
                "enquiry": enquiry,
                "about": step_label(tournament, enquiry.step),
                "question": thread[0].body if thread else "",
                "later": [
                    {"message": m, "answer": m.kind == EnquiryMessage.Kind.REPLY}
                    for m in thread[1:]
                ],
                "waits": waits,
                "status": WAITING_FOR_ANSWER if waits else ANSWERED if replied else CLOSED,
            }
        )
    return rows
