"""Organizer overrides of a stage's computed outcomes: the place shown for a team (``PLACE``) and
its qualified / not qualified mark against the computed cut (``QUALIFICATION``).

The computed ranking is never touched: ``standings.compute`` and ``ranking.final_ranking`` still
feed seeding, Advance and the awards. An override only changes what is *shown*, next to an
"overridden" mark, and has a required reason, an audit entry and "Reset to computed". Advance
pre-ticks its picks by the qualification marks.

Publishing: the league's last stage is its final ranking. Hosts see the current overrides. The
public sees them only through the snapshot taken when a host published the final ranking, so a
later change is an unpublished change until the host publishes again. Earlier stages are live
standings, shown to everyone as they are.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from core.activity.audit import audit_context
from core.concurrency import snapshot_token
from core.models import PlaceOverride, QualifyOverride, Stage
from core.roles import Cap
from soccer.results.standings import shared_places

MAX_REASON = 200


@dataclass(frozen=True)
class Override:
    """One kind of hand-set value of a team in a stage: a row of ``model`` with the value in
    ``field``, its reason and who set it."""

    model: type
    field: str
    #: The value in the audit entry's words, and what "reset" puts back.
    words: Callable[[object], str]
    reset_words: str

    def of(self, stage_id: int) -> dict[int, PlaceOverride | QualifyOverride]:
        """``{team id: row}`` of a stage."""
        return {row.team_id: row for row in self.model.objects.filter(stage_id=stage_id)}

    def token(self, team, row) -> str:
        """The stale-save token of the team's ``row`` (None: not set), as a host sees it."""
        value = None if row is None else [getattr(row, self.field), row.reason]
        return snapshot_token(team, {self.field: value})

    def set(self, stage: Stage, team, value, reason: str, user) -> None:
        """Set or change it; the reason is in the audit entry."""
        reason = reason.strip()[:MAX_REASON]
        row = self.model.objects.filter(stage=stage, team=team).first()
        row = row or self.model(stage=stage, team=team)
        setattr(row, self.field, value)
        row.reason, row.set_by = reason, user
        with audit_context(
            additional_data={"override": f"{team.name}: {self.words(value)} ({reason})"}
        ):
            row.save()

    def reset(self, stage: Stage, team) -> bool:
        """Back to the computed value; False when it was not overridden."""
        row = self.model.objects.filter(stage=stage, team=team).first()
        if row is None:
            return False
        with audit_context(
            additional_data={"override": f"reset {team.name} {self.reset_words}to computed"}
        ):
            row.delete()
        return True


PLACE = Override(PlaceOverride, "place", lambda place: f"place {place}", "")
QUALIFICATION = Override(
    QualifyOverride,
    "qualifies",
    lambda qualifies: "qualified" if qualifies else "not qualified",
    "qualification ",
)


@dataclass(frozen=True)
class Shown:
    place: int
    reason: str = ""


def is_final_stage(stage: Stage) -> bool:
    """The stage whose ranking is the league's final ranking: its last one."""
    return not Stage.objects.filter(league_id=stage.league_id, order__gt=stage.order).exists()


def _published_places(league, stage_id: int) -> dict[str, int]:
    """``{str(team id): place}`` of the snapshot, empty when it is of another stage."""
    snap = league.final_ranking_published_places or {}
    return (snap.get("places") or {}) if snap.get("stage") == stage_id else {}


def shown_for(stage: Stage, caps) -> dict[int, Shown]:
    """What this viewer sees: ``{team id: Shown}``."""
    league = stage.league
    host = Cap.SCHEDULE_EDIT in caps
    if not host and is_final_stage(stage):
        if league.final_ranking_published_at is None:
            return {}
        return {int(t): Shown(place) for t, place in _published_places(league, stage.pk).items()}
    return {
        t: Shown(o.place, o.reason if host else "")  # the reason is for organizers
        for t, o in PLACE.of(stage.pk).items()
    }


def _with_places(rows, shown: dict[int, Shown], **cleared) -> list:
    """``rows`` with the overridden places in, still in the computed order."""
    return [
        row
        if (over := shown.get(row.team.pk)) is None
        else replace(
            row,
            place=over.place,
            shared=False,
            overridden=True,
            computed_place=row.place,
            override_reason=over.reason,
            **cleared,
        )
        for row in rows
    ]


def _still_shared(rows):
    """A computed tie keeps its "=" only while another team still stands on the place."""
    held = shared_places(row.place for row in rows)
    return [
        replace(row, shared=False) if row.shared and row.place not in held else row for row in rows
    ]


def apply_to_standings(rows, shown: dict[int, Shown]):
    """Standings rows with the overridden places in, in display order."""
    if not shown:
        return rows
    rows = _still_shared(_with_places(rows, shown, resolved_by_fallback=False))
    return sorted(rows, key=lambda r: (r.place, not r.overridden, r.rank))


def apply_to_ranking(ranking, shown: dict[int, Shown]):
    """A ``FinalRanking`` with the overridden places in, in display order."""
    if not shown or not ranking.rows:
        return ranking
    rows = _with_places(ranking.rows, shown)
    rows.sort(key=lambda r: (r.place is not None, r.place or 0, not r.overridden))
    return replace(ranking, rows=_still_shared(rows))


def snapshot_for(league) -> dict | None:
    """The value for ``League.final_ranking_published_places`` at publish time."""
    last = Stage.objects.filter(league=league).order_by("-order").first()
    if last is None:
        return None
    places = {str(team_id): row.place for team_id, row in PLACE.of(last.pk).items()}
    return {"stage": last.pk, "places": places}


def unpublished_change(league, final_stage_id: int | None) -> bool:
    """Published, and the last stage's overrides differ from what was published."""
    return final_stage_id is not None and bool(
        leagues_with_unpublished_change({league: final_stage_id})
    )


def leagues_with_unpublished_change(last_stage_ids: dict) -> set[int]:
    """``{league: its last stage id}`` in, the league ids with an unpublished place change out;
    one query for all of them (the to-do list)."""
    published = {
        league: stage_id
        for league, stage_id in last_stage_ids.items()
        if league.final_ranking_published_at is not None
    }
    if not published:
        return set()
    current_by_stage: dict[int, dict[str, int]] = {}
    for stage_id, team_id, place in PlaceOverride.objects.filter(
        stage_id__in=set(published.values())
    ).values_list("stage_id", "team_id", "place"):
        current_by_stage.setdefault(stage_id, {})[str(team_id)] = place
    return {
        league.pk
        for league, stage_id in published.items()
        if _published_places(league, stage_id) != current_by_stage.get(stage_id, {})
    }


def apply_qualification(rows, cut, caps, stage):
    """``(rows, qualifying ids)``: the computed cut with the organizers' marks in. Rows get the
    mark, the computed value and (for hosts) the reason. Nothing is changed without a cut."""
    computed = tuple(cut.qualifying_team_ids) if cut is not None else ()
    if cut is None:
        return rows, computed
    host = Cap.SCHEDULE_EDIT in caps
    over = QUALIFICATION.of(stage.pk)
    if not over:
        return rows, computed
    ids = set(computed)
    out = []
    for row in rows:
        o = over.get(row.team.pk)
        if o is None:
            out.append(row)
            continue
        if o.qualifies and row.team.pk not in cut.withdrawn_team_ids:
            ids.add(row.team.pk)
        else:
            ids.discard(row.team.pk)
        out.append(
            replace(
                row,
                qual_overridden=True,
                qual_marked=o.qualifies,
                qual_computed=row.team.pk in computed,
                qual_reason=o.reason if host else "",
            )
        )
    return out, tuple(ids)


def qualify_forced(stage: Stage) -> dict[int, bool]:
    """``{team id: qualifies}`` for Advance's pre-ticked picks."""
    return {team_id: row.qualifies for team_id, row in QUALIFICATION.of(stage.pk).items()}
