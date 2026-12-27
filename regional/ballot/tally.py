"""Counting, and whether a count stands.

Plain arithmetic on numbers; nothing here reads the database.

A voter who lost a key gets a second one. If ballots came in while the first key was still on
the roll, nobody can rule out that the first key voted too, so each such reissue may have added
one ballot. A result is *valid* only if it stays the same with that many ballots taken away
from the winning side; otherwise the vote is run again.
"""

SIMPLE = "simple"
TWO_THIRDS = "two_thirds"


def contestable_reissues(reissues: list[tuple[int, int]], ballot_positions: list[int]) -> int:
    """How many reissues may have added a ballot.

    ``reissues`` are ``(old, new)`` roll positions: the key entered at ``old`` was replaced by
    the one entered at ``new``. The old key could sign ballots made at positions ``old`` up to
    ``new - 1``. A reissue with no ballot in that span added nothing: the old key never voted.
    """
    return sum(
        1 for old, new in reissues if any(old <= position < new for position in ballot_positions)
    )


def plurality(counts: dict[int, int], contestable: int) -> dict:
    """The option with the most ballots wins; a tie for first decides nothing."""
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    if not ranked or ranked[0][1] == 0:
        return _result(False, False, None, "No ballots were cast.")
    top = ranked[0][1]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if top == second:
        return _result(False, False, None, f"A tie at {top} for first place.")
    if top - second <= contestable:
        return _result(
            True,
            False,
            ranked[0][0],
            f"The lead is {top - second} and {_keys(contestable)} replaced while ballots came "
            "in, which could have made the difference.",
        )
    return _result(True, True, ranked[0][0], "")


def passes(yes: int, no: int, majority: str) -> bool:
    """Abstentions are not votes cast: only Yes and No count towards the majority."""
    if majority == TWO_THIRDS:
        return yes > 0 and 3 * yes >= 2 * (yes + no)
    return yes > no


def motion(yes: int, no: int, contestable: int, majority: str = SIMPLE) -> dict:
    """Whether a motion passed, and whether that would hold without the contestable ballots."""
    if yes + no == 0:
        return {**_result(False, False, None, "No Yes or No ballots were cast."), "passed": False}
    passed = passes(yes, no, majority)
    if passed:
        valid = passes(max(yes - contestable, 0), no, majority)
    else:
        # With every No in doubt and no Yes, nothing is left to count: that is no decision,
        # as with no ballots at all.
        no_left = max(no - contestable, 0)
        valid = yes + no_left > 0 and not passes(yes, no_left, majority)
    reason = ""
    if not valid:
        reason = (
            f"{_keys(contestable).capitalize()} replaced while ballots came in, which could "
            "have made the difference."
        )
    return {**_result(True, valid, None, reason), "passed": passed}


def _keys(count: int) -> str:
    return "1 key was" if count == 1 else f"{count} keys were"


def _result(decided: bool, valid: bool, winner: int | None, reason: str) -> dict:
    return {"decided": decided, "valid": valid, "winner": winner, "reason": reason}
