"""Readable labels for bracket placeholders ("Winner of IR#2:SF1" -> "Winner SF1")."""

from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX

TBD = "TBD"


def humanize_placeholder(placeholder: str) -> str:
    """ "Winner of IR#2:SF1" becomes "Winner SF1", "Runner-up of ..." "Loser SF1", empty "TBD".

    The stage part of a match code (``IR#2:``) is dropped; any other text is kept as typed.
    """
    if not placeholder:
        return TBD
    for prefix, word in ((WINNER_PREFIX, "Winner"), (RUNNERUP_PREFIX, "Loser")):
        if placeholder.startswith(prefix):
            code = placeholder[len(prefix) :]
            return f"{word} {code.rsplit(':', 1)[-1]}"
    return placeholder
