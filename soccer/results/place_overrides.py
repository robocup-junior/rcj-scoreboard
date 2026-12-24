"""Organizer overrides of computed places (2026-11-05): the standings position and the
final-ranking place.

The computed ranking is never touched: ``standings.compute`` and ``ranking.final_ranking`` still
feed seeding, Advance and the awards. An override only changes the place *shown*, next to an
"overridden" mark, and has a required reason, an audit entry and "Reset to computed".

Publishing: the league's last stage is its final ranking. Hosts see the current overrides. The
public sees them only through the snapshot taken when a host published the final ranking, so a
later change is an unpublished change until the host publishes again. Earlier stages are live
standings, shown to everyone as they are.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from core.activity.audit import audit_context
from core.concurrency import snapshot_token
from core.models import PlaceOverride, QualifyOverride, Stage
from core.roles import Cap

MAX_REASON = 200


@dataclass(frozen=True)
class Shown:
    place: int
    reason: str = ""


def is_final_stage(stage: Stage) -> bool:
    """The stage whose ranking is the league's final ranking: its last one."""
    return not Stage.objects.filter(league_id=stage.league_id, order__gt=stage.order).exists()


def current(stage: Stage) -> dict[int, PlaceOverride]:
    return {o.team_id: o for o in PlaceOverride.objects.filter(stage=stage)}


def current_places(stage_id: int) -> dict[str, int]:
    """``{str(team id): place}`` as stored in the publish snapshot."""
    rows = PlaceOverride.objects.filter(stage_id=stage_id).values_list("team_id", "place")
    return {str(team_id): place for team_id, place in rows}


def shown_for(stage: Stage, caps) -> dict[int, Shown]:
    """What this viewer sees: ``{team id: Shown}``."""
    league = stage.league
    host = Cap.SCHEDULE_EDIT in caps
    if not host and is_final_stage(stage):
        snap = league.final_ranking_published_places or {}
        if league.final_ranking_published_at is None or snap.get("stage") != stage.pk:
            return {}
        return {int(t): Shown(place) for t, place in (snap.get("places") or {}).items()}
    rows = current(stage)
    return {
        t: Shown(o.place, o.reason if host else "")  # the reason is for organizers
        for t, o in rows.items()
    }


def place_token(team, override: Shown | PlaceOverride | None) -> str:
    """The stale-save token of the team's place set by hand (None: not set), as a host sees it."""
    return snapshot_token(
        team, {"place": [override.place, override.reason] if override is not None else None}
    )


def apply_to_standings(rows, shown: dict[int, Shown]):
    """Standings rows with the overridden places in, in display order."""
    if not shown:
        return rows
    out = []
    for row in rows:
        over = shown.get(row.team.pk)
        if over is None:
            out.append(row)
            continue
        out.append(
            replace(
                row,
                place=over.place,
                shared=False,
                resolved_by_fallback=False,
                overridden=True,
                computed_place=row.place,
                override_reason=over.reason,
            )
        )
    return sorted(out, key=lambda r: (r.place, not r.overridden, r.rank))


def apply_to_ranking(ranking, shown: dict[int, Shown]):
    """A ``FinalRanking`` with the overridden places in, in display order."""
    if not shown or not ranking.rows:
        return ranking
    rows = []
    for row in ranking.rows:
        over = shown.get(row.team.pk)
        if over is None:
            rows.append(row)
            continue
        rows.append(
            replace(
                row,
                place=over.place,
                shared=False,
                overridden=True,
                computed_place=row.place,
                override_reason=over.reason,
            )
        )
    rows.sort(key=lambda r: (r.place is not None, r.place or 0, not r.overridden))
    return replace(ranking, rows=rows)


def unpublished_change(league, final_stage_id: int | None) -> bool:
    """Published, and the last stage's overrides differ from what was published."""
    if league.final_ranking_published_at is None or final_stage_id is None:
        return False
    snap = league.final_ranking_published_places or {}
    published = snap.get("places") or {} if snap.get("stage") == final_stage_id else {}
    return published != current_places(final_stage_id)


def snapshot_for(league) -> dict | None:
    """The value for ``League.final_ranking_published_places`` at publish time."""
    last = Stage.objects.filter(league=league).order_by("-order").first()
    if last is None:
        return None
    return {"stage": last.pk, "places": current_places(last.pk)}


def _describe(team, place, reason):
    return f"{team.name}: place {place} ({reason})"


def set_override(stage: Stage, team, place: int, reason: str, user) -> PlaceOverride:
    """Set or change the override; the reason is in the audit entry."""
    reason = reason.strip()[:MAX_REASON]
    existing = PlaceOverride.objects.filter(stage=stage, team=team).first()
    with audit_context(additional_data={"override": _describe(team, place, reason)}):
        if existing is None:
            return PlaceOverride.objects.create(
                stage=stage, team=team, place=place, reason=reason, set_by=user
            )
        existing.place, existing.reason, existing.set_by = place, reason, user
        existing.save()
        return existing


def reset_override(stage: Stage, team) -> bool:
    existing = PlaceOverride.objects.filter(stage=stage, team=team).first()
    if existing is None:
        return False
    with audit_context(additional_data={"override": f"reset {team.name} to computed"}):
        existing.delete()
    return True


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
    changed = set()
    for league, stage_id in published.items():
        snap = league.final_ranking_published_places or {}
        before = (snap.get("places") or {}) if snap.get("stage") == stage_id else {}
        if before != current_by_stage.get(stage_id, {}):
            changed.add(league.pk)
    return changed


# --- Qualification marks (the computed cut) ---------------------------------------------------


def qualify_current(stage: Stage) -> dict[int, QualifyOverride]:
    return {o.team_id: o for o in QualifyOverride.objects.filter(stage=stage)}


def qualify_token(team, override: QualifyOverride | None) -> str:
    """The stale-save token of the team's qualification mark (None: not marked)."""
    return snapshot_token(
        team, {"qualifies": [override.qualifies, override.reason] if override is not None else None}
    )


def apply_qualification(rows, cut, caps, stage):
    """``(rows, qualifying ids)``: the computed cut with the organizers' marks in. Rows get the
    mark, the computed value and (for hosts) the reason. Nothing is changed without a cut."""
    computed = tuple(cut.qualifying_team_ids) if cut is not None else ()
    if cut is None:
        return rows, computed
    host = Cap.SCHEDULE_EDIT in caps
    over = qualify_current(stage)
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
                qual_computed=row.team.pk in computed,
                qual_reason=o.reason if host else "",
            )
        )
    return out, tuple(ids)


def qualify_forced(stage: Stage) -> dict[int, bool]:
    """``{team id: qualifies}`` for Advance's pre-ticked picks."""
    return {
        team_id: qualifies
        for team_id, qualifies in QualifyOverride.objects.filter(stage=stage).values_list(
            "team_id", "qualifies"
        )
    }


def set_qualify(stage: Stage, team, qualifies: bool, reason: str, user) -> QualifyOverride:
    reason = reason.strip()[:MAX_REASON]
    word = "qualified" if qualifies else "not qualified"
    existing = QualifyOverride.objects.filter(stage=stage, team=team).first()
    with audit_context(additional_data={"override": f"{team.name}: {word} ({reason})"}):
        if existing is None:
            return QualifyOverride.objects.create(
                stage=stage, team=team, qualifies=qualifies, reason=reason, set_by=user
            )
        existing.qualifies, existing.reason, existing.set_by = qualifies, reason, user
        existing.save()
        return existing


def reset_qualify(stage: Stage, team) -> bool:
    existing = QualifyOverride.objects.filter(stage=stage, team=team).first()
    if existing is None:
        return False
    with audit_context(
        additional_data={"override": f"reset {team.name} qualification to computed"}
    ):
        existing.delete()
    return True
