"""A league's code inside its match codes: ``IR#1:SF1`` is league IR, stage 1, label SF1.

Renaming a league renames its matches too (E-03): ``rename_league`` swaps the prefix of the
codes and of the "Winner of …" / "Runner-up of …" placeholders that name them, so a bracket
planned ahead still finds its rows by code when it is generated. The league form and the
admin both save a league through ``renaming_matches``. A league in use keeps its code on the
league form (``LeagueForm``), so there these are the rows of a bracket or Swiss rounds planned
ahead; the admin has no such lock and renames played matches too.
"""

from contextlib import contextmanager

from auditlog.models import LogEntry
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _

from core.activity.audit import log_bulk, updated_changes
from core.archive import lock_tournament
from core.models import League
from rescue.models import RescueRun
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match

_PLACEHOLDERS = ("home_placeholder", "away_placeholder")


class MatchCodeTaken(Exception):
    """A renamed match code already belongs to another match or a Rescue run of the
    tournament."""

    def __init__(self, code):
        super().__init__(
            _(
                "With this code, a match of this league would be %(code)s, a code another match "
                "or Rescue run of this tournament already has. Pick another code."
            )
            % {"code": code}
        )


def _prefix(abbrev):
    return f"{abbrev}#"


_LEADS = ("", WINNER_PREFIX, RUNNERUP_PREFIX)


def _swap(text, before, after, leads=_LEADS):
    for lead in leads:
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
    a new code already belongs to another match or a Rescue run of the tournament (runs
    keep their codes when their league is renamed); call it in the transaction that saves
    the rename, so that undoes it.

    Writes with ``update()``, not ``Match.save()``: save validates the whole row, and a
    result stored under the league's earlier scoring (a forfeit 3:0 after points per win
    became 5) would refuse a rename that touches no result. So this bumps the version and
    logs each row itself, as save would.
    """
    before, after = _prefix(old), _prefix(league.abbrev)
    rows = Match.objects.select_for_update(of=("self",)).select_related("stage__league")
    renamed = []
    for match in rows.filter(stage__league=league).order_by("pk"):
        # A code carries the prefix itself; only a placeholder may lead with "Winner of ".
        values = {
            name: value
            for name, leads in (("code", ("",)), *((p, _LEADS) for p in _PLACEHOLDERS))
            if (value := _swap(getattr(match, name), before, after, leads)) != getattr(match, name)
        }
        snapshot = match.published_snapshot or {}
        published = {
            name: _swap(snapshot[name], before, after)
            for name in _PLACEHOLDERS
            if snapshot.get(name)
        }
        if any(value != snapshot[name] for name, value in published.items()):
            values["published_snapshot"] = {**snapshot, **published}
        if values:
            renamed.append((match, values))

    codes = {values["code"]: match.pk for match, values in renamed if "code" in values}
    taken = (
        Match.objects.filter(tournament_id=league.tournament_id, code__in=codes)
        .exclude(pk__in=codes.values())
        .order_by("code")
        .values_list("code", flat=True)
        .first()
    ) or RescueRun.first_code_held(league.tournament_id, codes)
    if taken is not None:
        raise MatchCodeTaken(taken)

    now = timezone.now()
    changes = {}
    for match, values in renamed:
        changes[match.pk] = updated_changes(match, **values)
        Match.objects.filter(pk=match.pk).update(**values, version=F("version") + 1, updated_at=now)
        # The entry names the row as it is now (object_repr, the Activity filter by code).
        for name, value in values.items():
            setattr(match, name, value)
    log_bulk(
        [match for match, _values in renamed],
        action=LogEntry.Action.UPDATE,
        changes_for=lambda match: changes[match.pk],
    )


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
        # Tournament first, like every writer of a stage: a generation that reads the league's
        # code (round robin, a blank match code) finishes before the rename starts.
        lock_tournament(league.tournament_id, refuse_archived=False)
        stored = (
            League.objects.select_for_update().values_list("abbrev", flat=True).get(pk=league.pk)
        )
    yield
    if stored is not None and league.abbrev != stored:
        rename_league(league, stored)
