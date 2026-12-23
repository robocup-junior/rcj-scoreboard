"""Tournament numbers shared by soccer matches and Rescue runs.

Both sports reserve numbers on creation, individually or in batches. Byes have no
number. Deleting or regenerating a stage frees nothing, so printed sheets, QR codes
and bookmarks stay valid.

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
    from rescue.models import RescueRun
    from soccer.models.schedule import ScheduleTemplate

    with transaction.atomic():
        locked = ScheduleTemplate.objects.select_for_update().filter(tournament_id=tournament_id)
        template = locked.first()
        if template is None:  # a tournament that predates its template
            ScheduleTemplate.objects.get_or_create(tournament_id=tournament_id)
            template = locked.get()
        top = template.last_match_number
        for model in (Match, RescueRun):
            rows = model._base_manager.filter(tournament_id=tournament_id)
            top = max(top, rows.aggregate(top=Max("number"))["top"] or 0)
        first = top + 1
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
    """The ``tournament`` match for a number or a stage-local code (in any case), or None. A code
    that fits several matches only when case is ignored finds none of them."""
    qs = (Match.objects.all() if queryset is None else queryset).filter(tournament=tournament)
    number = ref if isinstance(ref, int) else parse_number(ref)
    if number is not None:
        found = qs.filter(number=number).first()
        if found is not None:
            return found
    code = str(ref).strip()
    exact = qs.filter(code=code).first()
    if exact is not None:
        return exact
    found = list(qs.filter(code__iexact=code)[:2])
    return found[0] if len(found) == 1 else None
