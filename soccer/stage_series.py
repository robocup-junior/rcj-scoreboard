"""A league's stages as a series (setup wizard step "Stages", S13 and S28).

The host picks the first stage's type (Swiss, round robin, group phase, finals/knockout), then
adds more stages, each with its type and how it takes its teams from the stage before it
("best N of the previous stage" or "top K of each group"). Usually the non-knockout stages come
first and the knockouts after, but any order is accepted.

Nothing here is a new kind of stage. The services that already exist do the work:

* a stage and its ``SoccerStageConfig`` are made as ``soccer.stage_plan.create_stage_plan`` makes
  them (``seed_source_stage`` is the stage before, ``takes_to_place`` is how many it takes);
* **a group phase is one round-robin stage whose entries carry a ``group`` number.** The
  round-robin generator already plays a double or single round robin inside each group. The
  group count is remembered in the wizard state (``core.wizard.series_meta``) until teams exist;
* "top K of each group" is carried by ``takes_to_place = K x groups`` on the receiving stage,
  and ``soccer.services.auto_seed.source_ranking`` ranks a grouped stage by place in its group
  first, so "places 1..K x groups" are exactly the top K of every group;
* fixtures: round-robin and Swiss round 1 come from ``soccer.fixtures.generate_fixtures`` for the
  league's first stage when it has teams; a knockout gets its bracket slots from
  ``plan_single_elim``. Later non-knockout stages are filled from their source once it is played.

Saving again edits: a row that names an existing stage renames it and, while it has no fixtures,
changes its setup; only new rows create stages.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction

from core import wizard
from core.audit import created_changes, log_bulk
from core.models import Stage, StageEntry
from soccer.fixtures import generate_fixtures
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import (
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
    knockout_choice_for,
    knockout_choices,
    parse_knockout_choice,
)

SWISS = "swiss"
ROUND_ROBIN = "round_robin"
GROUPS = "group"
KNOCKOUT = "knockout"
KINDS = [
    (SWISS, "Swiss"),
    (ROUND_ROBIN, "Round robin"),
    (GROUPS, "Group phase"),
    (KNOCKOUT, "Finals / knockout"),
]
BEST_N = "best_n"
GROUP_TOP = "group_top"
INTAKES = [
    (BEST_N, "The best N teams overall"),
    (GROUP_TOP, "The top K of each group"),
]
MAX_GROUPS = 8
DEFAULT_SWISS_ROUNDS = 5


class SeriesError(Exception):
    """Host-facing refusal; nothing was saved."""


@dataclass
class Row:
    """One stage of the series, as the page shows and posts it."""

    name: str = ""
    kind: str = SWISS
    stage_id: int | None = None
    rounds: int | None = None  # Swiss rounds
    legs: int = 1  # round robin / group phase: 1 single, 2 double
    groups: int = 2  # group phase
    size: str = "4"  # knockout: a value of ``knockout_choices``
    intake: str = BEST_N
    n: int | None = None  # best N, or K per group
    locked: bool = False  # the stage has fixtures: only its name can change
    errors: list[str] = field(default_factory=list)


# -- reading the stages as rows -------------------------------------------------------------


def rows_for(league) -> list[Row]:
    """The league's stages as rows, in order."""
    meta = wizard.series_meta(league.tournament)
    stages = list(league.stages.order_by("order").select_related("soccer_config"))
    rows = []
    for stage in stages:
        config = getattr(stage, "soccer_config", None)
        info = meta.get(str(stage.pk), {})
        row = Row(name=stage.name, stage_id=stage.pk)
        row.locked = stage.matches.exists()
        if stage.stage_type == STAGE_TYPE_SWISS:
            row.kind, row.rounds = SWISS, config.swiss_rounds if config else None
        elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
            row.kind = KNOCKOUT
            row.size = knockout_choice_for(config) if config else "4"
        else:
            row.legs = (config.rr_legs if config else 1) or 1
            groups = _group_count(stage, info)
            row.kind, row.groups = (GROUPS, groups) if groups >= 2 else (ROUND_ROBIN, 2)
        if rows:
            row.intake = info.get("intake", BEST_N)
            if row.intake == GROUP_TOP:
                row.n = info.get("k")
            elif config is not None:
                # A knockout shows how many teams it takes too, so the typed "4" survives Save.
                row.n = config.takes_to_place
        rows.append(row)
    return rows


def _group_count(stage, info) -> int:
    used = stage.entries.exclude(group__isnull=True).values_list("group", flat=True).distinct()
    return max([len(set(used)), int(info.get("groups", 0) or 0)])


def parse_rows(post, abbrev: str, *, keep_blank: bool = False) -> list[Row]:
    """The rows a league's section posted (``s.<abbrev>.<n>.<field>``), in row order.

    A new row without a name is dropped, unless ``keep_blank``: the page is shown again with
    "Add stage" and must keep what was typed (a Swiss round count before the name, say).
    """
    pattern = re.compile(rf"^s\.{re.escape(abbrev)}\.(\d+)\.name$")
    indexes = sorted(int(m.group(1)) for key in post if (m := pattern.match(key)))
    rows = []
    for i in indexes:

        def get(name, default="", i=i):
            return post.get(f"s.{abbrev}.{i}.{name}", default).strip()

        def number(name, default=None, i=i):
            raw = get(name)
            return int(raw) if raw.isdigit() else default

        stage_id = number("id")
        kind = get("kind", SWISS)
        row = Row(
            name=" ".join(get("name").split()),
            kind=kind if kind in dict(KINDS) else SWISS,
            stage_id=stage_id,
            rounds=number("rounds"),
            legs=2 if get("legs") == "2" else 1,
            groups=number("groups", 2),
            size=get("size", "4") or "4",
            intake=get("intake", BEST_N),
            n=number("n"),
        )
        if row.kind == KNOCKOUT and row.intake == BEST_N:
            # A knockout takes exactly its size, so the count is never typed (the box is hidden).
            row.n = None
        if row.name or row.stage_id or keep_blank:
            rows.append(row)
    return rows


# -- checking the series --------------------------------------------------------------------


def check(rows: list[Row]) -> None:
    """Raise ``SeriesError`` for a series that does not fit together (all problems named)."""
    problems = []
    valid_sizes = {value for value, _ in knockout_choices()}
    for i, row in enumerate(rows):
        label = row.name or f"Stage {i + 1}"
        if not row.name:
            problems.append(f"{label}: give the stage a name.")
        if len(row.name) > 100:
            problems.append(f"{label}: the name is longer than 100 characters.")
        if row.kind == SWISS and row.rounds is not None and row.rounds < 1:
            problems.append(f"{label}: Swiss needs at least 1 round.")
        if row.kind == GROUPS and not 2 <= row.groups <= MAX_GROUPS:
            problems.append(f"{label}: a group phase has 2 to {MAX_GROUPS} groups.")
        if row.kind == KNOCKOUT and row.size not in valid_sizes:
            problems.append(f"{label}: pick the size of the knockout.")
        if i == 0:
            continue
        previous = rows[i - 1]
        if row.intake == GROUP_TOP:
            if previous.kind != GROUPS:
                problems.append(
                    f"{label}: top K of each group needs a group phase just before it "
                    f"({previous.name or 'the previous stage'} is not one)."
                )
            elif not row.n or row.n < 1:
                problems.append(f"{label}: say how many of each group go on (K).")
        elif row.n is not None and row.n < 1:
            problems.append(f"{label}: best N needs a number of 1 or more.")
        if row.kind == KNOCKOUT and row.size in valid_sizes:
            wanted = takes(row, previous)
            needed = _knockout_teams(row.size)
            if row.intake == GROUP_TOP and wanted is not None and wanted != needed:
                problems.append(
                    f"{label}: {row.n} of each of {previous.groups} groups is {wanted} teams, "
                    f"but this knockout takes {needed}."
                )
            elif row.intake == BEST_N and row.n not in (None, needed):
                problems.append(
                    f"{label}: a knockout of this size takes {needed} teams, not {row.n}."
                )
    if problems:
        raise SeriesError(" ".join(problems))


def _knockout_teams(size: str) -> int:
    """How many teams a knockout of this ``knockout_choices`` value takes."""
    return parse_knockout_choice(size, third_place_match=True)[1]


def takes(row: Row, previous: Row | None) -> int | None:
    """How many teams ``row`` takes from the stage before it (``takes_to_place``); ``None``:
    every team. A knockout takes exactly its size; "top K per group" is K times the groups."""
    if previous is None:
        return None
    if row.kind == KNOCKOUT:
        return _knockout_teams(row.size) if row.intake == BEST_N else row.n * previous.groups
    if row.intake == GROUP_TOP and previous.kind == GROUPS and row.n:
        return row.n * previous.groups
    return row.n


# -- writing --------------------------------------------------------------------------------


@dataclass
class Result:
    created: list[Stage] = field(default_factory=list)
    renamed: int = 0
    entered: int = 0  # teams entered into the first stage
    generated: list[str] = field(default_factory=list)  # stages with fixtures now
    notes: list[str] = field(default_factory=list)


def apply_series(league, rows: list[Row], *, actor=None, with_teams: bool = True) -> Result:
    """Create the new stages, edit the existing ones, and generate what can be generated.

    The caller holds the tournament lock inside its transaction. Raises ``SeriesError`` before
    writing anything when the series does not fit together.
    """
    check(rows)
    existing = {s.pk: s for s in league.stages.select_related("soccer_config")}
    for row in rows:
        if row.stage_id is not None and row.stage_id not in existing:
            raise SeriesError(f"{row.name}: that stage no longer exists. Reload the page.")
    ids = [r.stage_id for r in rows]
    kept = [i for i in ids if i is not None]
    if kept != [pk for pk in existing if pk in set(kept)] or ids[: len(kept)] != kept:
        raise SeriesError(
            "Stages that exist stay in their order, and new stages go after them. Reload the page."
        )
    teams_count = league.teams.count()
    for row in rows:
        if row.kind == SWISS and row.rounds is None:
            row.rounds = suggested_rounds(teams_count)
    meta = dict(wizard.series_meta(league.tournament))
    result = Result()
    stages: list[Stage] = []
    order = max((s.order for s in existing.values()), default=0)
    for i, row in enumerate(rows):
        previous = rows[i - 1] if i else None
        source = stages[-1] if stages else None
        stage = existing.get(row.stage_id) if row.stage_id else None
        if stage is None:
            order += 1
            stage = _create(league, row, order, source, takes(row, previous))
            result.created.append(stage)
        else:
            _edit(stage, row, source, takes(row, previous), result)
        new_meta = _meta(row, previous)
        if stage.pk in existing and stage.matches.exists():
            # A stage with fixtures keeps its intake and group count: the page must not show
            # a value the stage does not use (V5-5).
            if new_meta != meta.get(str(stage.pk), new_meta):
                result.notes.append(
                    f"{stage.name} already has fixtures: its intake and groups were not "
                    "changed. Change them on the stage page."
                )
            new_meta = meta.get(str(stage.pk), new_meta)
        meta[str(stage.pk)] = new_meta
        stages.append(stage)
    wizard.save_series_meta(league.tournament, meta)
    for stage, row in zip(stages, rows, strict=True):
        if stage in result.created and row.kind == KNOCKOUT:
            _plan_bracket(stage, result, actor)
    if with_teams and stages:
        _enter_and_generate(league, stages[0], rows[0], result, actor)
    return result


def _meta(row: Row, previous: Row | None) -> dict:
    data: dict = {}
    if row.kind == GROUPS:
        data["groups"] = row.groups
    if previous is not None:
        data["intake"] = row.intake
        if row.intake == GROUP_TOP:
            data["k"] = row.n
    return data


def _config_values(row: Row) -> dict:
    if row.kind == SWISS:
        return {"swiss_rounds": row.rounds or DEFAULT_SWISS_ROUNDS}
    if row.kind == KNOCKOUT:
        fmt, size = parse_knockout_choice(row.size, third_place_match=True)
        return {
            "se_bracket_size": size,
            "knockout_format": fmt,
            "third_place_match": not (fmt == "page_playoff" and size == 3),
        }
    return {"rr_legs": row.legs}


def _stage_type(row: Row) -> str:
    return {
        SWISS: STAGE_TYPE_SWISS,
        KNOCKOUT: STAGE_TYPE_SINGLE_ELIM,
    }.get(row.kind, STAGE_TYPE_ROUND_ROBIN)


def _create(league, row: Row, order: int, source, taken) -> Stage:
    stage = Stage.objects.create(
        league=league,
        name=row.name,
        order=order,
        league_app=SOCCER_LEAGUE_APP,
        stage_type=_stage_type(row),
    )
    SoccerStageConfig.objects.create(
        stage=stage,
        takes_from_place=1,
        takes_to_place=taken,
        seed_source_stage=source,
        **_config_values(row),
    )
    return stage


def _edit(stage: Stage, row: Row, source, taken, result: Result) -> None:
    config = stage.soccer_config
    changes = []
    if stage.name != row.name:
        stage.name = row.name
        stage.save(update_fields=["name"])
        result.renamed += 1
    if stage.matches.exists():
        if _stage_type(row) != stage.stage_type or any(
            getattr(config, k) != v for k, v in _config_values(row).items()
        ):
            result.notes.append(
                f"{stage.name} already has fixtures: its type and size were not changed. "
                "Change them on the stage page."
            )
        return
    if _stage_type(row) != stage.stage_type:
        result.notes.append(
            f"{stage.name}: the type of an existing stage is not changed here. Add a new stage "
            "instead, or change the stage on its page."
        )
        return
    for key, value in _config_values(row).items():
        if getattr(config, key) != value:
            setattr(config, key, value)
            changes.append(key)
    if source is not None and config.seed_source_stage_id != source.pk:
        config.seed_source_stage = source
        changes.append("seed_source_stage")
    if config.takes_to_place != taken:
        config.takes_to_place = taken
        changes.append("takes_to_place")
    if changes:
        config.save(update_fields=changes)


def _plan_bracket(stage: Stage, result: Result, actor) -> None:
    try:
        with transaction.atomic():
            plan_single_elim(stage, actor=actor)
    except FixtureGenerationError as exc:
        result.notes.append(f"{stage.name}: bracket slots not planned ({_first(exc)}).")


def _first(exc) -> str:
    messages = getattr(exc, "messages", None) or [str(exc)]
    return messages[0]


def team_order(league):
    """The league's teams in seed order: seeds first, then start numbers, then the id."""
    teams = list(league.teams.all())
    return sorted(
        teams,
        key=lambda t: (
            t.seed is None,
            t.seed or 0,
            t.start_number is None,
            t.start_number or 0,
            t.pk,
        ),
    )


def snake_groups(teams: list, count: int) -> list[tuple[object, int]]:
    """``[(team, group number)]``: seeds dealt to groups 1..count and back, so the groups are
    level (seed 1 and seed ``2 * count`` share a group)."""
    out = []
    for i, team in enumerate(teams):
        lap, pos = divmod(i, count)
        out.append((team, pos + 1 if lap % 2 == 0 else count - pos))
    return out


def _enter_and_generate(league, first: Stage, row: Row, result: Result, actor) -> None:
    """The league's teams into the first stage (in groups for a group phase), then its fixtures,
    unless the stage already has entries or fixtures."""
    if first.entries.exists() or first.matches.exists():
        return
    teams = team_order(league)
    if not teams:
        result.notes.append(
            "No teams yet, so no fixtures were made. Add teams, then open the fixtures and "
            "calendar of the first stage to generate them."
        )
        return
    if row.kind == KNOCKOUT:
        # A knockout as the first stage takes every team; its bracket is generated from
        # the Fixtures page once the teams are seeded.
        pairs = [(t, None) for t in teams]
    elif row.kind == GROUPS:
        pairs = snake_groups(teams, row.groups)
    else:
        pairs = [(t, None) for t in teams]
    entries = StageEntry.objects.bulk_create(
        StageEntry(stage=first, team=team, group=group, seed=i)
        for i, (team, group) in enumerate(pairs, start=1)
    )
    log_bulk(entries, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
    result.entered = len(entries)
    if row.kind == KNOCKOUT:
        return
    try:
        with transaction.atomic():
            generate_fixtures(first, actor=actor)
    except FixtureGenerationError as exc:
        result.notes.append(f"{first.name}: fixtures not generated ({_first(exc)}).")
        return
    result.generated.append(first.name)


def next_row(rows: list[Row]) -> Row:
    """The row "Add stage" suggests after ``rows``. Only a default: every type stays on offer.

    After a bigger knockout, the matching smaller one (semi-finals, then the final); after the
    final, a round robin (never Swiss); otherwise a knockout after a stage that is not one.
    """
    if not rows or rows[-1].kind != KNOCKOUT:
        return Row(name="", kind=KNOCKOUT if rows else SWISS)
    last = rows[-1]
    try:
        teams = _knockout_teams(last.size)
    except ValueError:
        teams = 2
    if teams <= 2:
        return Row(name="", kind=ROUND_ROBIN)
    half = max(2, teams // 2)
    size = str(half) if str(half) in dict(knockout_choices()) else "2"
    return Row(name="", kind=KNOCKOUT, size=size)


def suggested_rounds(team_count: int) -> int:
    """Swiss rounds for ``team_count`` teams: enough to separate them, never a forced rematch."""
    if team_count < 2:
        return DEFAULT_SWISS_ROUNDS
    return max(1, min(math.ceil(math.log2(team_count)) + 1, team_count - 1))


__all__ = [
    "BEST_N",
    "GROUPS",
    "GROUP_TOP",
    "INTAKES",
    "KINDS",
    "KNOCKOUT",
    "ROUND_ROBIN",
    "SWISS",
    "Result",
    "Row",
    "SeriesError",
    "apply_series",
    "check",
    "knockout_choices",
    "next_row",
    "parse_rows",
    "rows_for",
    "takes",
]
