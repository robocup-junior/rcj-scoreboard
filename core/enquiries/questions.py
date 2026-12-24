"""What someone asked, for their own pages (the contact page, the volunteer page)."""

from django.utils.translation import gettext_lazy as _

from core.enquiries.models import Enquiry, EnquiryMessage
from core.people.checklist import step_label

ANSWERED = _("Answered")
WAITING_FOR_ANSWER = _("Waiting for an answer")

#: What the contact page asks "What is it about?". Staff may sort an enquiry under a league
#: too, which the asker reads as "Something else".
TOPICS = {
    Enquiry.Category.ACCOMMODATION: _("Accommodation"),
    Enquiry.Category.REGISTRATION: _("Registration"),
    Enquiry.Category.VISA: _("Visa letter"),
    Enquiry.Category.GENERAL: _("Something else"),
}


def earlier_questions(user, tournament=None) -> list[dict]:
    """What ``user`` asked (in ``tournament``, else everywhere), newest first, each with what
    the staff answered and whether it ``waits`` for an answer. Staff notes are never part of
    it."""
    asked = (
        Enquiry.objects.filter(asker=user)
        .select_related("tournament")
        .order_by("-created_at", "-pk")
        .prefetch_related("messages")
    )
    if tournament is not None:
        asked = asked.filter(tournament=tournament)
    rows = []
    for enquiry in asked:
        thread = [m for m in enquiry.messages.all() if m.kind != EnquiryMessage.Kind.NOTE]
        waits = enquiry.awaits_staff and not enquiry.is_done
        about = step_label(enquiry.tournament, enquiry.step) if enquiry.step else ""
        rows.append(
            {
                "enquiry": enquiry,
                "about": about,
                "topic": about or TOPICS.get(enquiry.category, TOPICS[Enquiry.Category.GENERAL]),
                "question": thread[0].body if thread else "",
                "later": [
                    {"message": m, "answer": m.kind == EnquiryMessage.Kind.REPLY}
                    for m in thread[1:]
                ],
                "waits": waits,
                "status": WAITING_FOR_ANSWER if waits else ANSWERED,
            }
        )
    return rows
