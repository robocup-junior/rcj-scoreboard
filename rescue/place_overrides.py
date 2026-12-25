"""Places set by hand in the Rescue rankings: a team's place in the league's Overall ranking
(``RescueOverallOverride``) and in a run stage's ranking (``core.PlaceOverride``, the row soccer
keeps for its tables, written through ``soccer.results.place_overrides``).

The computed ranking is never touched: the Overall still weighs the computed stage results. An
override only changes the place shown, next to an "overridden" mark, and has a required reason, an
audit entry and "Reset to computed". Both are set on the Ranking page and shown to the staff only:
the published Overall ranking keeps the computed places.
"""

from functools import cached_property

from core.activity.audit import audit_context
from core.concurrency import snapshot_token
from core.models import PlaceOverride
from rescue.models import RescueOverallOverride
from rescue.ranking import Ranking, compute_ranking
from rescue.ranking_overall import Overall, compute_overall
from soccer.results.place_overrides import MAX_REASON, PLACE

#: A typo guard, far above any real field.
MAX_PLACE = 999


class _Places:
    """The places set by hand in one ranking, called ``name``, as they were when first read."""

    name: str
    rows: object  # the override rows, a queryset

    @cached_property
    def _current(self) -> dict[int, tuple[int, str]]:
        """``{team id: (place, reason)}``."""
        return {t: (p, r) for t, p, r in self.rows.values_list("team_id", "place", "reason")}

    def token(self, team) -> str:
        """The stale-save token of ``team``'s place: the override form posts it back, so a save
        from an older page is refused."""
        override = self._current.get(team.pk)
        return snapshot_token(team, {"place": list(override) if override else None})

    def apply(self, rows) -> None:
        """Put the places into ``rows`` (the ranking's, best first) and those in display order: by
        place, a hand-set place before a computed one of the same number, teams without a place
        last. Each row gets the ``override_token`` its override form posts."""
        for row in rows:
            row.override_token = self.token(row.team)
            if row.team.pk in self._current:
                place, row.override_reason = self._current[row.team.pk]
                row.computed_place, row.rank, row.overridden = row.rank, place, True
        if self._current:
            rows.sort(key=lambda r: (r.rank is None, r.rank or 0, not r.overridden))


class StagePlaces(_Places):
    def __init__(self, stage):
        self.stage, self.name = stage, stage.name
        self.rows = PlaceOverride.objects.filter(stage=stage)

    def set(self, team, place: int, reason: str, user) -> None:
        PLACE.set(self.stage, team, place, reason, user)

    def reset(self, team) -> bool:
        return PLACE.reset(self.stage, team)


class OverallPlaces(_Places):
    name = "the Overall ranking"

    def __init__(self, league):
        self.league = league
        self.rows = RescueOverallOverride.objects.filter(league=league)

    def set(self, team, place: int, reason: str, user) -> None:
        """Set or change the team's place; the reason is in the audit entry."""
        reason = reason[:MAX_REASON]
        note = f"{team.name}: Overall place {place} ({reason})"
        with audit_context(additional_data={"override": note}):
            RescueOverallOverride.objects.update_or_create(
                league=self.league,
                team=team,
                defaults={"place": place, "reason": reason, "set_by": user},
            )

    def reset(self, team) -> bool:
        existing = self.rows.filter(team=team).first()
        if existing is None:
            return False
        note = f"reset {team.name} Overall place to computed"
        with audit_context(additional_data={"override": note}):
            existing.delete()
        return True


def staff_ranking(stage) -> Ranking:
    """The run stage's ranking as the staff see it, the places set by hand in."""
    ranking = compute_ranking(stage)
    StagePlaces(stage).apply(ranking.rows)
    return ranking


def staff_overall(league) -> Overall:
    """The league's Overall ranking as the staff see it, the places set by hand in."""
    overall = compute_overall(league)
    OverallPlaces(league).apply(overall.rows)
    return overall
