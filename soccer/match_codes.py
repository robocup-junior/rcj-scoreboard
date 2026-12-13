"""A league's code inside its match codes: ``IR#1:SF1`` is league IR, stage 1, label SF1.

Renaming a league renames its matches too (E-03): ``rename_league`` swaps the prefix of the
codes and of the "Winner of …" / "Runner-up of …" placeholders that name them, so a bracket
planned ahead still finds its rows by code when it is generated. The league form and the
admin both save a league through ``renaming_matches``. A league in use keeps its code on the
league form (``LeagueForm``), so in practice these are the rows of a bracket or Swiss rounds
planned ahead.
"""

from contextlib import contextmanager

from django.core.exceptions import ValidationError

from core.models import League
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match

_PLACEHOLDERS = ("home_placeholder", "away_placeholder")


class MatchCodeTaken(Exception):
    """A renamed match code already belongs to another match of the tournament."""

    def __init__(self, code):
        super().__init__(
            f"With this code, a match of this league would be {code}, a code another match "
            "of this tournament already has. Pick another code."
        )
        self.code = code


def _prefix(abbrev):
    return f"{abbrev}#"


def _swap(text, before, after):
    for lead in ("", WINNER_PREFIX, RUNNERUP_PREFIX):
        if text.startswith(lead + before):
            return lead + after + text.removeprefix(lead + before)
    return text


def rename_preview(league):
    """How many match codes a new code renames, and the first one before and with code NEW.

    For the edit form's warning; ``(0, None)`` when no code starts with the league's code.
    """
    before = _prefix(league.abbrev)
    codes = Match.objects.filter(stage__league=league, code__startswith=before)
    first = codes.order_by("stage__order", "sequence", "pk").values_list("code", flat=True).first()
    if first is None:
        return 0, None
    return codes.count(), (first, _swap(first, before, _prefix("NEW")))


def rename_league(league, old: str):
    """Give ``league``'s matches its new code in place of ``old``.

    Rewrites the match codes, the placeholders and their published copies. Codes that do
    not start with ``old`` (typed by hand) stay as they are. Raises ``MatchCodeTaken`` when
    a new code already belongs to another match of the tournament; call it in the
    transaction that saves the rename, so that undoes the rows already renamed.
    """
    before, after = _prefix(old), _prefix(league.abbrev)
    rows = Match.objects.select_for_update(of=("self",)).select_related("stage__league")
    matches = list(rows.filter(stage__league=league).order_by("pk"))
    for match in matches:
        fields = []
        for name in ("code", *_PLACEHOLDERS):
            if (value := _swap(getattr(match, name), before, after)) != getattr(match, name):
                setattr(match, name, value)
                fields.append(name)
        snapshot = match.published_snapshot or {}
        renamed = {
            name: _swap(snapshot[name], before, after)
            for name in _PLACEHOLDERS
            if snapshot.get(name)
        }
        if any(value != snapshot[name] for name, value in renamed.items()):
            match.published_snapshot = {**snapshot, **renamed}
            fields.append("published_snapshot")
        if fields:
            try:
                match.save(update_fields=fields)
            except ValidationError as exc:
                if "code" not in exc.error_dict:
                    raise
                raise MatchCodeTaken(match.code) from exc


@contextmanager
def renaming_matches(league):
    """Save ``league`` inside this block: when the save changes its code, its matches take the
    new one (``rename_league``).

    Use it in the save's transaction. It reads the stored code under a row lock, because
    another edit may have renamed the league since the form was built, and the match codes
    carry that code. Raises ``MatchCodeTaken`` after the save; the transaction then undoes it.
    """
    stored = None
    if league.pk:
        stored = (
            League.objects.select_for_update().values_list("abbrev", flat=True).get(pk=league.pk)
        )
    yield
    if stored is not None and league.abbrev != stored:
        rename_league(league, stored)
