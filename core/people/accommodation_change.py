"""The message about a bed that moved to another block (Shape 4): a change of only the block sends
the volunteer nothing by itself (``core.people.accommodation.confirm``), so whoever moved the bed
starts from this one."""

from html import escape

from core.people.accommodation import State, night_words
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest


def moved_message(tournament, request_pk, was_pk) -> tuple[AccommodationRequest, str, str] | None:
    """The message to start from after a change of only the block:
    ``(request, subject, HTML body)`` saying the bed of the confirmed request ``request_pk`` in
    ``tournament`` was in the block ``was_pk`` and is now in its own. None when either is not
    there, or the bed is in that block."""
    request = (
        AccommodationRequest.objects.filter(
            pk=request_pk, person__tournament=tournament, state=State.CONFIRMED
        )
        .select_related("person", "block")
        .first()
    )
    was = AccommodationBlock.objects.filter(pk=was_pk, tournament=tournament).first()
    if request is None or was is None or request.block_id in (None, was.pk):
        return None
    name = escape(tournament.name)
    body = (
        f"<p>Hi {escape(request.person.first_name)},</p>"
        f"<p>Your bed at <strong>{name}</strong> was in {escape(was.name)} and is now in "
        f"{escape(request.block.name)}. Your nights stay the same: "
        f"{night_words(request.confirmed_nights, long=True)}.</p>"
    )
    return request, f"Your bed moved - {tournament.name}", body
