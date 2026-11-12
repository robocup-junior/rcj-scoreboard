"""Match numbers: one per match, unique in the tournament (#37), never renumbered.

``Match.save()`` gives a match the tournament's next free number; the bulk writers
(``assign_numbers``) do the same, counting on ``ScheduleTemplate.last_match_number`` for rows they insert without ``save()``. Byes have no
number. Deleting or regenerating a stage frees nothing, so holes are fine and printed
sheets, QR codes and bookmarks stay valid.

``find_match`` is the one lookup: a number (``37`` or ``#37``) or, for old links and
typed codes, a stage-local code such as ``SE#2:07``.
"""

from django.db import transaction
from django.db.models import Max

from soccer.models.match import Match


def reserve_numbers(tournament_id, count: int = 1) -> int:
    """Hand out ``count`` consecutive numbers and return the first.

    The counter lives on the tournament's schedule template (``last_match_number``) and only
    goes up, so a deleted match's number is never given out again. The template row is locked
    first, so two writers cannot be handed the same number; inside a caller's transaction the
    lock is held until it ends (the callers that generate fixtures hold the tournament lock).
    The highest number in use counts too, for rows that were numbered by hand.
    """
    from soccer.models.schedule import ScheduleTemplate

    with transaction.atomic():
        locked = ScheduleTemplate.objects.select_for_update().filter(tournament_id=tournament_id)
        template = locked.first()
        if template is None:  # a tournament that predates its template
            ScheduleTemplate.objects.get_or_create(tournament_id=tournament_id)
            template = locked.get()
        top = Match._base_manager.filter(stage__league__tournament_id=tournament_id).aggregate(
            top=Max("number")
        )["top"]
        first = max(template.last_match_number, top or 0) + 1
        # Not ``save()``: the counter is not audited, and the lock is already held.
        locked.update(last_match_number=first + count - 1)
    return first


def next_number(tournament_id) -> int:
    """The next free number of the tournament (see ``reserve_numbers``)."""
    return reserve_numbers(tournament_id, 1)


def assign_numbers(matches, tournament_id) -> None:
    """Number the unsaved ``matches`` that need one, in order, before a ``bulk_create``;
    the counter advances by the whole batch."""
    matches = list(matches)
    needing = [m for m in matches if not m.is_bye and m.number is None]
    for match in matches:
        if match.is_bye:
            match.number = None
    if needing:
        first = reserve_numbers(tournament_id, len(needing))
        for offset, match in enumerate(needing):
            match.number = first + offset


def parse_number(text) -> int | None:
    """``37``, ``#37`` or `` 37 `` as 37; anything else (a code like ``SE#2:07``) as None."""
    text = str(text).strip().lstrip("#").strip()
    return int(text) if text.isascii() and text.isdigit() else None


def find_match(tournament, ref, queryset=None):
    """The ``tournament`` match for a number or a stage-local code, or None."""
    qs = Match.objects.filter(stage__league__tournament=tournament)
    if queryset is not None:
        qs = queryset.filter(stage__league__tournament=tournament)
    number = ref if isinstance(ref, int) else parse_number(ref)
    if number is not None:
        found = qs.filter(number=number).first()
        if found is not None:
            return found
    return qs.filter(code=str(ref).strip()).first()
