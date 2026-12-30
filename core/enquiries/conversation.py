"""What was written between a volunteer and the people who decide their application, as one
conversation: the questions a decider asked and the answers, and what the volunteer asked on the
contact page or by e-mail with the replies. The enquiries keep their own page and access rules."""

from django.db.models import Prefetch, Q

from core.enquiries import access
from core.enquiries.models import EnquiryMessage
from core.mail.models import OutboundEmail
from core.people.approval_models import ApplicationDecision

_NOT_SENT = {OutboundEmail.Status.ERROR, OutboundEmail.Status.DROPPED}


def _name(user) -> str:
    return (user.get_full_name() or user.email) if user else "The organizers"


def _enquiry_lines(enquiry) -> list[dict]:
    return [
        {
            "theirs": message.kind == EnquiryMessage.Kind.INBOUND,
            "who": _name(message.author),
            "body": message.body,
            "at": message.created_at,
            "by_email": message.by_email,
            "not_sent": bool(message.outbound and message.outbound.status in _NOT_SENT),
        }
        for message in enquiry.messages.all()
    ]


def load_conversations(people: list, tournament, staff) -> None:
    """Set on each of ``people`` their ``conversation``, oldest message first, and
    ``open_enquiry``, the oldest enquiry that waits for a reply, or None. Only the enquiries
    ``staff`` sees on the Enquiries page count; their staff notes are left out."""
    by_pk = {person.pk: person for person in people}
    by_user = {person.user_id: person for person in people if person.user_id}
    for person in people:
        person.conversation, person.open_enquiry = [], None
    if not people:
        return

    steps = ApplicationDecision.objects.filter(
        person__in=by_pk,
        action__in=(ApplicationDecision.Action.ASK, ApplicationDecision.Action.ANSWER),
    ).exclude(note="")
    for step in steps.select_related("actor"):
        by_pk[step.person_id].conversation.append(
            {
                "theirs": step.action == ApplicationDecision.Action.ANSWER,
                "answer": step.action == ApplicationDecision.Action.ANSWER,
                "who": _name(step.actor),
                "body": step.note,
                "at": step.created_at,
            }
        )

    written = EnquiryMessage.objects.exclude(kind=EnquiryMessage.Kind.NOTE)
    enquiries = (
        access.visible(tournament, staff)
        .filter(Q(person__in=by_pk) | Q(asker__in=by_user))
        .order_by("created_at", "pk")
        .prefetch_related(
            Prefetch("messages", queryset=written.select_related("author", "outbound"))
        )
    )
    for enquiry in enquiries:
        person = by_user.get(enquiry.asker_id) or by_pk.get(enquiry.person_id)
        person.conversation += _enquiry_lines(enquiry)
        if enquiry.awaits_staff and not enquiry.is_done and person.open_enquiry is None:
            person.open_enquiry = enquiry
    for person in people:
        person.conversation.sort(key=lambda line: line["at"])
