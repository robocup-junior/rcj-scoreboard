"""Match numbers: one per match, unique in the tournament (#37), never renumbered.

``Match.save()`` gives a match the tournament's next free number; the bulk writers
(``assign_numbers``) do the same for rows they insert without ``save()``. Byes have no
number. Deleting or regenerating a stage frees nothing, so holes are fine and printed
sheets, QR codes and bookmarks stay valid.

``find_match`` is the one lookup: a number (``37`` or ``#37``) or, for old links and
typed codes, a stage-local code such as ``SE#2:07``.
"""

from django.db import transaction
from django.db.models import Max

from soccer.models.match import Match


def next_number(tournament_id) -> int:
    """The tournament's highest number plus one.

    Inside a transaction the tournament row is locked first, so two writers cannot be
    handed the same number (the callers that generate fixtures already hold that lock).
    """
    from core.models import Tournament

    if transaction.get_connection().in_atomic_block:
        Tournament.objects.select_for_update().filter(pk=tournament_id).first()
    top = Match._base_manager.filter(stage__league__tournament_id=tournament_id).aggregate(
        top=Max("number")
    )["top"]
    return (top or 0) + 1


def assign_numbers(matches, tournament_id) -> None:
    """Number the unsaved ``matches`` that need one, in order, before a ``bulk_create``."""
    following = None
    for match in matches:
        if match.is_bye:
            match.number = None
        elif match.number is None:
            following = next_number(tournament_id) if following is None else following + 1
            match.number = following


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
