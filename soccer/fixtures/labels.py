"""Readable labels for bracket placeholders ("Winner of IR#2:SF1" -> "Winner SF1")."""

import re

from django.utils.translation import gettext

from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX

_STAGE_PREFIX = re.compile(r"^[^:]*#\d+:")
_LARGE_ROUND = re.compile(r"^(R\d+):(\d+)$")


def humanize_placeholder(placeholder: str) -> str:
    """ "Winner of IR#2:SF1" becomes "Winner SF1", "Runner-up of ..." "Loser SF1", empty "TBD".

    The stage part of a match code (``IR#2:``) is dropped; any other text is kept as typed.
    Rounds of 16 and up keep the round: ``Winner of IR#2:R16:3`` becomes "Winner R16 #3".
    """
    if not placeholder:
        return gettext("TBD")
    for prefix, word in (
        (WINNER_PREFIX, gettext("Winner %(match)s")),
        (RUNNERUP_PREFIX, gettext("Loser %(match)s")),
    ):
        if placeholder.startswith(prefix):
            code = placeholder[len(prefix) :]
            code = _STAGE_PREFIX.sub("", code)
            large = _LARGE_ROUND.match(code)
            if large:  # "R16:3" -> "R16 #3", so the round stays visible
                code = f"{large[1]} #{large[2]}"
            return word % {"match": code}
    return placeholder
