"""A league's code inside its match codes: ``IR#1:SF1`` is league IR, stage 1, label SF1.

Renaming a league renames its matches too (E-03): ``rename_league`` swaps the prefix of the
codes and of the "Winner of …" / "Runner-up of …" placeholders that name them, so a bracket
planned ahead still finds its rows by code when it is generated. A league in use keeps its
code (``LeagueForm``), so in practice these are the rows of a bracket or Swiss rounds planned
ahead.
"""

from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match

_PLACEHOLDERS = ("home_placeholder", "away_placeholder")


def code_prefix(abbrev: str) -> str:
    """What every match code of the league with code ``abbrev`` starts with."""
    return f"{abbrev}#"


def rename_league(league, old: str) -> int:
    """Give ``league``'s matches its new code in place of ``old``; returns how many changed.

    Rewrites the match codes, the placeholders and their published copies. Codes that do
    not start with ``old`` (typed by hand) stay as they are. Call it in the transaction that
    saves the rename.
    """
    before, after = code_prefix(old), code_prefix(league.abbrev)
    if before == after:
        return 0

    def swap(text):
        for lead in ("", WINNER_PREFIX, RUNNERUP_PREFIX):
            if text.startswith(lead + before):
                return lead + after + text.removeprefix(lead + before)
        return text

    changed = 0
    rows = Match.objects.select_for_update(of=("self",)).select_related("stage__league")
    for match in rows.filter(stage__league=league).order_by("pk"):
        fields = []
        for name in ("code", *_PLACEHOLDERS):
            if (value := swap(getattr(match, name))) != getattr(match, name):
                setattr(match, name, value)
                fields.append(name)
        snapshot = match.published_snapshot or {}
        renamed = {name: swap(snapshot[name]) for name in _PLACEHOLDERS if snapshot.get(name)}
        if any(value != snapshot[name] for name, value in renamed.items()):
            match.published_snapshot = {**snapshot, **renamed}
            fields.append("published_snapshot")
        if fields:
            match.save(update_fields=fields)
            changed += 1
    return changed
