"""Changing the teams of a paired match by hand: the Teams card on the match page (PA-01).

Refused: a match no longer to play (Reopen a played one first), a bye, a Swiss round that is
not paired yet (the pairing fills its rows), the same team on both sides, a team that is not an
active team of the stage (of the match's group, in a group stage), and a stale version.
Asked first ("Change anyway"): a new team busy at that time (another match, a Rescue run, or a
calendar item such as its interview), a Swiss rematch, and a knockout side that stops following
its feeder. The change waits for Publish like every other edit, and so does a result the new
teams play before then (``soccer.publish.snapshot.published_view``); the referees it gives a
conflict of interest are unassigned, and changing the teams back does not reassign them.
"""

from __future__ import annotations

from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.archive import TournamentArchived, lock_tournament
from core.calendar.busy import holds
from core.models import StageEntry, Team
from core.team_events.service import events_overlapping
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX, is_planned_row, planned_rows
from soccer.fixtures.swiss import _played_pairs
from soccer.models import Match
from soccer.referees.assignments import unassign_conflicted_referees
from soccer.schedule.timing import effective_match_duration

SIDES = ("home", "away")
FEEDER_PREFIXES = (WINNER_PREFIX, RUNNERUP_PREFIX)

#: Why a match with this status cannot change teams.
_STATUS_REFUSALS = {
    Match.Status.COMPLETED: gettext_lazy(
        "%(match)s is completed: only a match still to play can change teams. Reopen it first."
    ),
    Match.Status.FORFEITED: gettext_lazy(
        "%(match)s is forfeited: only a match still to play can change teams. Reopen it first."
    ),
    Match.Status.CANCELLED: gettext_lazy(
        "%(match)s is cancelled: only a match still to play can change teams."
    ),
    Match.Status.WITHDRAWN_FORFEIT: gettext_lazy(
        "%(match)s is withdrawn forfeit: only a match still to play can change teams."
    ),
}
_PICK_TEAM = {"home": gettext_lazy("Pick a home team."), "away": gettext_lazy("Pick a away team.")}
_STOPS_FOLLOWING = {
    "home": gettext_lazy(
        "The home side stops following “%(feeder)s”: reporting that match no longer sets it."
    ),
    "away": gettext_lazy(
        "The away side stops following “%(feeder)s”: reporting that match no longer sets it."
    ),
}


class TeamChangeError(Exception):
    """The change is refused; the message says why."""


class TeamChangeNeedsConfirmation(Exception):
    """The change goes through after "Change anyway"; ``warnings`` say what it breaks."""

    def __init__(self, warnings: list[str]):
        super().__init__(" ".join(warnings))
        self.warnings = warnings


def team_choices(match):
    """The teams ``match`` may take: the stage's active teams, its group's in a group stage."""
    entries = StageEntry.objects.filter(stage_id=match.stage_id, status=StageEntry.Status.ACTIVE)
    if match.group is not None:
        entries = entries.filter(group=match.group)
    return Team.objects.filter(pk__in=entries.values("team_id")).order_by("name")


def match_refusal(match) -> str | None:
    """Why ``match`` cannot change teams at all, or None (the match page shows the card)."""
    if match.is_bye:
        return _("%(match)s is a bye: there is no opponent to change.") % {"match": match.code}
    if match.status != Match.Status.SCHEDULED:
        return _STATUS_REFUSALS[match.status] % {"match": match.code}
    if match.stage_round_id is not None and match.stage_round.paired_at is None:
        return _("Round %(number)s is not paired yet: the pairing sets its teams.") % {
            "number": match.stage_round.index
        }
    if is_planned_row(match) and planned_rows(match.stage):
        return _("%(stage)s is a bracket planned ahead: Generate sets its teams.") % {
            "stage": match.stage.name
        }
    return None


def _refusal(match, picks: dict) -> str | None:
    if refusal := match_refusal(match):
        return refusal
    for side, team in picks.items():
        if team is None and getattr(match, f"{side}_team_id") is not None:
            return str(_PICK_TEAM[side])
    home, away = picks["home"], picks["away"]
    if home is not None and home == away:
        return _("%(team)s cannot play itself: pick two different teams.") % {"team": home.name}
    allowed = set(team_choices(match).values_list("pk", flat=True))
    for team in (home, away):
        if team is not None and team.pk not in allowed:
            text = (
                _("%(team)s is not an active team of group %(group)s of %(stage)s.")
                if match.group
                else _("%(team)s is not an active team of %(stage)s.")
            )
            return text % {"team": team.name, "group": match.group, "stage": match.stage.name}
    return None


def _changed_sides(match, picks: dict) -> list[str]:
    return [side for side in SIDES if getattr(match, f"{side}_team") != picks[side]]


def _newcomers(match, picks: dict) -> list:
    """The picked teams that are not in ``match`` now."""
    current = {match.home_team_id, match.away_team_id}
    return [t for t in picks.values() if t is not None and t.pk not in current]


def _warnings(match, picks: dict) -> list[str]:
    found = []
    current = {match.home_team_id, match.away_team_id}
    newcomers = _newcomers(match, picks)
    if match.scheduled_start is not None:
        start = match.scheduled_start
        end = start + effective_match_duration(match)
        tournament = match.stage.league.tournament
        for team in newcomers:
            hits = holds(tournament, start, end, team_ids=[team.pk], exclude_matches=[match.pk])
            events = events_overlapping(tournament, [team.pk], start, end)
            labels = [hold.label for hold in hits] + [event.name for event in events]
            if labels:
                text = _("%(team)s is already busy at this time (%(what)s).")
                found.append(text % {"team": team.name, "what": ", ".join(labels)})
    home, away = picks["home"], picks["away"]
    pair = frozenset(t.pk for t in (home, away) if t is not None)
    rematch = match.stage_round_id is not None and len(pair) == 2 and pair != current
    if rematch and pair in _played_pairs(match.stage):
        text = _("Rematch: %(home)s and %(away)s already played.")
        found.append(text % {"home": home.name, "away": away.name})
    for side in _changed_sides(match, picks):
        placeholder = getattr(match, f"{side}_placeholder")
        if placeholder.startswith(FEEDER_PREFIXES):
            found.append(_STOPS_FOLLOWING[side] % {"feeder": placeholder})
    return found


def change_teams(match, home, away, *, version, confirmed=False) -> list | None:
    """Put ``home`` and ``away`` (``Team`` or None for a side still waiting) on ``match``.

    Raises ``TeamChangeError`` for a refusal and ``TeamChangeNeedsConfirmation`` for warnings
    not ``confirmed``. Returns the referee assignments removed for a new conflict of interest,
    or None when the match has these teams already.
    """
    picks = {"home": home, "away": away}
    with transaction.atomic():
        try:
            lock_tournament(match.stage.league.tournament_id)
        except TournamentArchived as exc:
            raise TeamChangeError(str(exc)) from exc
        current = (
            Match.objects.select_for_update(of=("self",))
            .select_related("stage__league__tournament", "stage_round", "home_team", "away_team")
            .get(pk=match.pk)
        )
        if current.version != version:
            raise TeamChangeError(
                _("%(match)s was changed meanwhile. Check it and pick the teams again.")
                % {"match": current.code}
            )
        if refusal := _refusal(current, picks):
            raise TeamChangeError(refusal)
        changed = _changed_sides(current, picks)
        if not changed:
            return None
        if not confirmed and (warnings := _warnings(current, picks)):
            raise TeamChangeNeedsConfirmation(warnings)
        newcomers = [team.pk for team in _newcomers(current, picks)]
        for side in changed:
            setattr(current, f"{side}_team", picks[side])
            if getattr(current, f"{side}_placeholder").startswith(FEEDER_PREFIXES):
                setattr(current, f"{side}_placeholder", "")
        removed = unassign_conflicted_referees(current, newcomers)
        current.save()
    return removed
