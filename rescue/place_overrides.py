"""Organizer overrides of computed Rescue places (RNK-021): a team's place in the league's Overall
ranking (``RescueOverallOverride``) and in a run stage's ranking (``core.PlaceOverride``, the row
soccer keeps for its tables, written through ``soccer.results.place_overrides``).

As for soccer, the computed ranking is never touched: the Overall still weighs the computed stage
results. An override only changes the place shown, next to an "overridden" mark, and has a
required reason, an audit entry and "Reset to computed". Both are set on the Ranking page.

Stage rankings are internal. The overrides are too, for now: the published Overall ranking shows
the computed places until publishing the places set by hand is built (the Ranking page and its
PDF exports show them to the staff).
"""

from core.activity.audit import audit_context
from core.concurrency import snapshot_token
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
    "token",
    "with_tokens",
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


def token(team, override: tuple[int, str] | None) -> str:
    """The stale-save token of ``team``'s place set by hand (``override``, or None for none) in
    one ranking: the override form posts it back, so a save from an older page is refused."""
    return snapshot_token(team, {"place": list(override) if override else None})


def with_tokens(rows, overrides: dict[int, tuple[int, str]]):
    """Give each row the ``override_token`` its place override form posts."""
    for row in rows:
        row.override_token = token(row.team, overrides.get(row.team.pk))
    return rows


def apply(rows, overrides: dict[int, tuple[int, str]]):
    """``rows`` (a stage's or the Overall ranking's, best first) with the places set by hand in,
    in display order: by place, a hand-set place before a computed one of the same number, teams
    without a place last. Sorts and returns ``rows`` itself."""
    if not overrides:
        return rows
    for row in rows:
        over = overrides.get(row.team.pk)
        if over is None:
            continue
        row.computed_place, row.rank = row.rank, over[0]
        row.overridden = True
        row.override_reason = over[1]
    rows.sort(key=lambda r: (r.rank is None, r.rank or 0, not r.overridden))
    return rows


def set_overall(league, team, place: int, reason: str, user) -> RescueOverallOverride:
    """Set or change the team's Overall place; the reason is in the audit entry."""
    reason = reason.strip()[:MAX_REASON]
    note = f"{team.name}: Overall place {place} ({reason})"  # not translated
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
        additional_data={
            "override": f"reset {team.name} Overall place to computed"  # not translated
        }
    ):
        existing.delete()
    return True
