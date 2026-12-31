"""How a push row ends when it is not sent any further (#746)."""

from django.utils import timezone

from core.mail.models import OutboundEmail

Status = OutboundEmail.Status


def end(row, status, reason) -> dict:
    """The fields that end a row early. One that a phone already took stays sent, with a note
    about the others."""
    if row.reached_a_phone:
        return {
            "status": Status.SENT,
            "sent_at": timezone.now(),
            "reason": f"Not sent to the person's other phones: {reason}",
        }
    return {"status": status, "reason": reason}
