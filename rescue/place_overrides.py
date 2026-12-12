"""Organizer overrides of computed Rescue places (RNK-021): a team's place in the league's Overall
ranking (``RescueOverallOverride``) and in a run stage's ranking (``core.PlaceOverride``, the row
soccer keeps for its tables, written through ``soccer.results.place_overrides``).

As for soccer, the computed ranking is never touched: the Overall still weighs the computed stage
results. An override only changes the place shown, next to an "overridden" mark, and has a
required reason, an audit entry and "Reset to computed". Both are set on the Ranking page.

Stage rankings are internal. The public sees the Overall ranking while it is published, as it is
now, so with the places set by hand and the mark, never the reason.
"""

from core.activity.audit import audit_context
from core.models import PlaceOverride
from rescue.models import RescueOverallOverride
from soccer.results.place_overrides import MAX_REASON
from soccer.results.place_overrides import reset_override as reset_stage
from soccer.results.place_overrides import set_override as set_stage

__all__ = [
    "MAX_PLACE",
    "apply",
    "overall_overrides",
    "reset_overall",
    "reset_stage",
    "set_overall",
    "set_stage",
    "stage_overrides",
]

#: A typo guard, far above any real field.
MAX_PLACE = 999


def overall_overrides(league) -> dict[int, tuple[int, str]]:
    """``{team id: (place, reason)}`` of the league's Overall ranking."""
    rows = RescueOverallOverride.objects.filter(league=league).values_list(
        "team_id", "place", "reason"
    )
    return {team_id: (place, reason) for team_id, place, reason in rows}


def stage_overrides(stage) -> dict[int, tuple[int, str]]:
    """``{team id: (place, reason)}`` of a run stage's ranking."""
    rows = PlaceOverride.objects.filter(stage=stage).values_list("team_id", "place", "reason")
    return {team_id: (place, reason) for team_id, place, reason in rows}


def apply(rows, overrides: dict[int, tuple[int, str]], *, reasons: bool = True):
    """``rows`` (a stage's or the Overall ranking's, best first) with the places set by hand in,
    in display order: by place, a hand-set place before a computed one of the same number, teams
    without a place last. Sorts and returns ``rows`` itself. ``reasons`` False leaves the reasons
    out (they are for organizers)."""
    if not overrides:
        return rows
    for row in rows:
        over = overrides.get(row.team.pk)
        if over is None:
            continue
        row.computed_place, row.rank = row.rank, over[0]
        row.overridden = True
        row.override_reason = over[1] if reasons else ""
    rows.sort(key=lambda r: (r.rank is None, r.rank or 0, not r.overridden))
    return rows


def set_overall(league, team, place: int, reason: str, user) -> RescueOverallOverride:
    """Set or change the team's Overall place; the reason is in the audit entry."""
    reason = reason.strip()[:MAX_REASON]
    note = f"{team.name}: Overall place {place} ({reason})"
    with audit_context(additional_data={"override": note}):
        override, _created = RescueOverallOverride.objects.update_or_create(
            league=league, team=team, defaults={"place": place, "reason": reason, "set_by": user}
        )
    return override


def reset_overall(league, team) -> bool:
    existing = RescueOverallOverride.objects.filter(league=league, team=team).first()
    if existing is None:
        return False
    with audit_context(
        additional_data={"override": f"reset {team.name} Overall place to computed"}
    ):
        existing.delete()
    return True
