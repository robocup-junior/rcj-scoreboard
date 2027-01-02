"""A league's stages as a series (setup wizard step "Stages", S13 and S28).

The host picks the first stage's type (Swiss, round robin, group phase, finals/knockout), then
adds more stages, each with its type. A stage that is not a knockout also says how it takes its
teams from the stage before it ("best N of the previous stage" or "top K of each group"); a
knockout has no such choice: it takes as many teams as its size needs, tier by tier (the groups'
winners, then the runners-up, then the best of the next place; S04). Usually the non-knockout
stages come first and the knockouts after, but any order is accepted.

Nothing here is a new kind of stage. The services that already exist do the work:

* a stage and its ``SoccerStageConfig`` are made as ``soccer.stages.plan.create_stage_plan`` makes
  them (``seed_source_stage`` is the stage before, ``takes_to_place`` is how many it takes);
* **a group phase is one round-robin stage whose entries carry a ``group`` number.** The
  round-robin generator already plays its legs (single, double, triple, ...) inside each group. The
  group count is remembered in the wizard state (``core.setup.wizard.series_meta``) until teams exist;
* "top K of each group" is carried by ``takes_to_place = K x groups`` and receiving intake
  metadata; auto-seeding uses group-first order for it and for every knockout, and overall
  standings for best N;
* fixtures: round-robin and Swiss round 1 come from ``soccer.fixtures.generate_fixtures`` for the
  league's first stage when it has teams; a knockout gets its bracket slots from
  ``plan_single_elim``. Later non-knockout stages are filled from their source once it is played.

Saving again edits: a row that names an existing stage renames it and, while it has no fixtures,
changes its setup; only new rows create stages.

The last stage carries the tick "This is the last round" (F04): the host says the plan is
complete. It starts ticked only for a grand final (a knockout that plays the final); any other
last stage, a lone Swiss or round robin too, is ticked by hand, so nobody forgets to add the
stages after it (P05a). Saved, it is remembered in the series memory like the group count.
"""

from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import Count
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from core.activity.audit import created_changes, log_bulk
from core.models import Stage, StageEntry
from core.setup import wizard
from soccer.fixtures import generate_fixtures
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.single_elim import is_planned_row, plan_single_elim
from soccer.models import (
    MAX_RR_LEGS,
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
    knockout_choice_for,
    knockout_choices,
    max_rounds_for,
    parse_knockout_choice,
    plays_third_place,
)
from soccer.stages.intake import capacity as intake_capacity

SWISS = "swiss"
ROUND_ROBIN = "round_robin"
GROUPS = "group"
KNOCKOUT = "knockout"
KINDS = [
    (SWISS, gettext_lazy("Swiss")),
    (ROUND_ROBIN, gettext_lazy("Round robin")),
    (GROUPS, gettext_lazy("Group stage")),
    (KNOCKOUT, gettext_lazy("Finals / knockout")),
]
BEST_N = "best_n"
GROUP_TOP = "group_top"
INTAKES = [
    (BEST_N, gettext_lazy("The best N teams overall")),
    (GROUP_TOP, gettext_lazy("The top K of each group")),
]
MAX_GROUPS = 8
DEFAULT_SWISS_ROUNDS = 5
#: The name a new row starts with for its type, until the host types one. Stored, so English.
DEFAULT_NAMES = {
    SWISS: "Swiss",  # not translated
    ROUND_ROBIN: "Round robin",  # not translated
    GROUPS: "Group stage",  # not translated
    KNOCKOUT: "Knockout",  # not translated
}
#: The series memory's key for the last stage's "This is the last round" tick (F04).
LAST = "last"


class SeriesError(Exception):
    """Host-facing refusal; nothing was saved."""


@dataclass
class Row:
    """One stage of the series, as the page shows and posts it."""

    name: str = ""
    kind: str = SWISS
    stage_id: int | None = None
    rounds: int | None = None  # Swiss rounds
    legs: int = 1  # round robin / group phase: how many times each pair plays
    groups: int = 2  # group phase
    size: str = "4"  # knockout: a value of ``knockout_choices``
    #: Knockout: the third-place tick; ``None``: the row did not carry one (see ``third_for``).
    third: bool | None = None
    #: The last row's "This is the last round" tick; ``None``: none posted or saved yet, so the
    #: default applies (see ``last_round``).
    last: bool | None = None
    intake: str = BEST_N
    n: int | None = None  # best N, or K per group
    locked: bool = False  # the stage has fixtures: only its name can change
    #: A saved stage's active entries, when it has any: the teams it plays with. Not posted; read
    #: by ``count_entries``.
    entered: int | None = None
    #: The page switched this row's "top K of each group" to "the best N" when the stage before
    #: stopped being a group phase, and switches it back if it becomes one again. Page state
    #: only: posted and shown again, never saved.
    group_top_was: bool = False
    errors: list[str] = field(default_factory=list)


# -- reading the stages as rows -------------------------------------------------------------


def rows_for(league) -> list[Row]:
    """The league's stages as rows, in order."""
    meta = wizard.series_meta(league.tournament)
    stages = list(league.stages.order_by("order").select_related("soccer_config"))
    rows = []
    for stage in stages:
        info = meta.get(str(stage.pk), {})
        grouped = stage.stage_type not in (STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM)
        row = _row(stage, info, _group_count(stage, info) if grouped else 0, first=not rows)
        row.locked = stage.matches.exists()
        rows.append(row)
    return count_entries(league, rows)


def count_entries(league, rows: list[Row]) -> list[Row]:
    """Set each row's ``entered`` from its saved stage's active entries (``None`` for a new row
    or a stage with no entries yet), so ``team_counts`` uses the teams a populated stage plays
    with instead of the planned count. Returns ``rows``."""
    ids = [row.stage_id for row in rows if row.stage_id is not None]
    counts = dict(
        StageEntry.objects.filter(
            stage__league=league, stage_id__in=ids, status=StageEntry.Status.ACTIVE
        )
        .values_list("stage_id")
        .order_by()
        .annotate(n=Count("pk"))
    )
    for row in rows:
        row.entered = counts.get(row.stage_id) or None
    return rows


def _row(stage, info: dict, groups: int, *, first: bool) -> Row:
    """A saved stage as a row; ``info`` is its series memory, ``groups`` its group count."""
    config = getattr(stage, "soccer_config", None)
    row = Row(name=stage.name, stage_id=stage.pk, last=info.get(LAST))
    if stage.stage_type == STAGE_TYPE_SWISS:
        row.kind, row.rounds = SWISS, config.swiss_rounds if config else None
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        row.kind = KNOCKOUT
        row.size = knockout_choice_for(config) if config else "4"
        row.third = plays_third_place(config) if config else None
    else:
        row.legs = (config.rr_legs if config else 1) or 1
        row.kind, row.groups = (GROUPS, groups) if groups >= 2 else (ROUND_ROBIN, 2)
    if not first and row.kind != KNOCKOUT:
        row.intake = info.get("intake", BEST_N)
        if row.intake == GROUP_TOP:
            row.n = info.get("k")
        elif config is not None:
            row.n = config.takes_to_place
    return row


def _group_count(stage, info, entered: int | None = None) -> int:
    """A round-robin stage's group count: the groups its entries carry (``entered``, when the
    caller counted them already), else the count remembered until teams exist."""
    if entered is None:
        used = stage.entries.exclude(group__isnull=True).values_list("group", flat=True).distinct()
        entered = len(set(used))
    return max([entered, int(info.get("groups", 0) or 0)])


def parse_rows(post, abbrev: str) -> list[Row]:
    """The rows a league's section posted (``s.<abbrev>.<n>.<field>``), in row order.

    Every posted row is kept, a new one without a name too: Save refuses it with "give the stage
    a name" instead of dropping it, and "Add stage" shows it again as it was typed.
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
            # A blank type stays blank (nothing is suggested after a final): Save asks for one.
            kind=kind if kind in dict(KINDS) or kind == "" else SWISS,
            stage_id=stage_id,
            rounds=number("rounds"),
            legs=number("legs", 1),
            groups=number("groups", 2),
            size=get("size", "4") or "4",
            # Only the last knockout row shows the tick (the page disables the others, which
            # post nothing): a row that carries the marker says what the box was.
            third=(get("third") == "1") if get("third_seen") == "1" else None,
            # Only the last row shows "This is the last round", with the same marker.
            last=(get("last") == "1") if get("last_seen") == "1" else None,
            intake=get("intake", BEST_N),
            n=number("n"),
            group_top_was=get("group_top_was") == "1",
        )
        if row.kind == KNOCKOUT:
            # A knockout has no intake choice and takes exactly its size (the boxes are hidden).
            row.intake, row.n = BEST_N, None
        rows.append(row)
    return rows


# -- checking the series --------------------------------------------------------------------


def _label(rows: list[Row], i: int) -> str:
    return rows[i].name or _("Stage %(number)s") % {"number": i + 1}


def check(rows: list[Row], team_count: int = 0) -> None:
    """Raise ``SeriesError`` for a series that does not fit together (all problems named).

    ``team_count`` is the league's teams: with it a new Swiss stage is checked against the teams
    it will play with (``team_counts``)."""
    problems = []
    valid_sizes = {value for value, _name in knockout_choices()}
    for i, row in enumerate(rows):
        values = {"stage": _label(rows, i)}
        if not row.name:
            problems.append(_("%(stage)s: give the stage a name.") % values)
        if len(row.name) > 100:
            problems.append(_("%(stage)s: the name is longer than 100 characters.") % values)
        if not row.kind:
            problems.append(_("%(stage)s: choose the type of the stage.") % values)
            continue
        if row.kind == SWISS and row.rounds is not None and row.rounds < 1:
            problems.append(_("%(stage)s: Swiss needs at least 1 round.") % values)
        if row.kind in (ROUND_ROBIN, GROUPS) and not 1 <= row.legs <= MAX_RR_LEGS:
            text = _("%(stage)s: a round robin has 1 to %(most)s legs.")
            problems.append(text % {**values, "most": MAX_RR_LEGS})
        if row.kind == GROUPS and not 2 <= row.groups <= MAX_GROUPS:
            text = _("%(stage)s: a group phase has 2 to %(most)s groups.")
            problems.append(text % {**values, "most": MAX_GROUPS})
        if row.kind == KNOCKOUT and row.size not in valid_sizes:
            problems.append(_("%(stage)s: pick the size of the knockout.") % values)
        if i == 0:
            continue
        previous = rows[i - 1]
        if row.kind == KNOCKOUT:
            continue  # it takes its size, tier by tier: nothing to choose, nothing to mismatch
        if row.intake == GROUP_TOP:
            if previous.kind != GROUPS:
                text = (
                    _(
                        "%(stage)s: top K of each group needs a group phase just before it "
                        "(%(previous)s is not one)."
                    )
                    if previous.name
                    else _(
                        "%(stage)s: top K of each group needs a group phase just before it "
                        "(the previous stage is not one)."
                    )
                )
                problems.append(text % {**values, "previous": previous.name})
            elif not row.n or row.n < 1:
                problems.append(_("%(stage)s: say how many of each group go on (K).") % values)
        elif row.n is not None and row.n < 1:
            problems.append(_("%(stage)s: best N needs a number of 1 or more.") % values)
    problems += _swiss_problems(rows, team_count)
    if problems:
        raise SeriesError(" ".join(problems))


def team_counts(rows: list[Row], team_count: int) -> list[int | None]:
    """How many teams each row plays with, as far as the series tells: a saved stage with
    entries its active entries (``entered``), else the first row the league's ``team_count``
    teams and a later row what it takes from the stage before (never more than that stage has).
    ``None``: not known yet (no teams and the row takes every team, or a knockout whose size is
    not chosen yet)."""
    valid_sizes = {value for value, _name in knockout_choices()}
    counts: list[int | None] = []
    for i, row in enumerate(rows):
        if row.entered:
            counts.append(row.entered)
            continue
        if i == 0:
            counts.append(team_count or None)
            continue
        if row.kind == KNOCKOUT and row.size not in valid_sizes:
            counts.append(None)
            continue
        before = counts[-1]
        taken = takes(row, rows[i - 1])
        counts.append(before if taken is None else min(taken, before or taken))
    return counts


def _swiss_problems(rows: list[Row], team_count: int) -> list[str]:
    """A new Swiss row with more rounds than its teams can play without a rematch."""
    problems = []
    for i, (row, n) in enumerate(zip(rows, team_counts(rows, team_count), strict=True)):
        if row.kind != SWISS or row.stage_id is not None or row.rounds is None or not n or n < 2:
            continue
        most = max_rounds_for(n)
        if row.rounds > most:
            text = ngettext(
                "%(stage)s: a Swiss stage with %(teams)s teams admits at most "
                "%(count)s round before rematches become forced.",
                "%(stage)s: a Swiss stage with %(teams)s teams admits at most "
                "%(count)s rounds before rematches become forced.",
                most,
            )
            problems.append(text % {"stage": _label(rows, i), "teams": n, "count": most})
    return problems


def shows_third(row: Row) -> bool:
    """Whether the knockout row has the third-place tick: only a stage that plays a final (the
    Final, the page playoff, a bracket that plays through). A stage that plays one round
    (Semi-finals, Quarter-finals, Round of 16) never has it."""
    return row.kind == KNOCKOUT and not row.size.startswith("round:")


def third_for(row: Row) -> bool:
    """Whether the knockout row plays a third-place match: its tick, else the default (on, but a
    plain Final has none: with the tick it is a final and a small final). A row that plays no
    final has none, whatever was posted."""
    if row.kind == KNOCKOUT and not shows_third(row):
        return False
    return row.third if row.third is not None else row.size != "2"


def _knockout_teams(size: str, third: bool = True) -> int:
    """How many teams a knockout of this ``knockout_choices`` value takes. The Final with the
    third-place tick takes four: the 2 winners and the 2 losers of the semi-finals before it."""
    return parse_knockout_choice(size, third_place_match=third)[1]


def takes(row: Row, previous: Row | None) -> int | None:
    """How many teams ``row`` takes from the stage before it (``takes_to_place``); ``None``:
    every team. A knockout takes exactly its size; "top K per group" is K times the groups."""
    if previous is None:
        return None
    if row.kind == KNOCKOUT:
        # What a knockout of this size takes: the one capacity rule, no places stored yet.
        return intake_capacity(
            STAGE_TYPE_SINGLE_ELIM, _knockout_teams(row.size, third_for(row)), None, ()
        )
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
    #: The saved plan's last stage has the tick "This is the last round".
    last: bool = False


def apply_series(league, rows: list[Row], *, actor=None, with_teams: bool = True) -> Result:
    """Create the new stages, edit the existing ones, and generate what can be generated.

    The caller holds the tournament lock inside its transaction. Raises ``SeriesError`` before
    writing anything when the series does not fit together.
    """
    teams_count = league.teams.count()
    count_entries(league, rows)
    check(rows, teams_count)
    existing = {s.pk: s for s in league.stages.select_related("soccer_config")}
    for row in rows:
        if row.stage_id is not None and row.stage_id not in existing:
            raise SeriesError(
                _("%(stage)s: that stage no longer exists. Reload the page.") % {"stage": row.name}
            )
    ids = [r.stage_id for r in rows]
    kept = [i for i in ids if i is not None]
    if kept != [pk for pk in existing if pk in set(kept)] or ids[: len(kept)] != kept:
        raise SeriesError(
            _(
                "Stages that exist stay in their order, and new stages go after them. Reload the "
                "page."
            )
        )
    for row, n in zip(rows, team_counts(rows, teams_count), strict=True):
        if row.kind == SWISS and row.rounds is None:
            # Enough rounds for the teams this stage plays with: never a forced rematch.
            row.rounds = suggested_rounds(n or 0)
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
        if (
            stage.pk in existing
            and stage.matches.exists()
            and stage.stage_type != STAGE_TYPE_SINGLE_ELIM
        ):
            # A stage with fixtures keeps its intake and group count: the page must not show
            # a value the stage does not use (V5-5). A knockout has neither: it always takes
            # its size tier by tier, whatever an older save stored.
            stored = meta.get(str(stage.pk))
            kept = new_meta if stored is None else {k: v for k, v in stored.items() if k != LAST}
            if new_meta != kept:
                result.notes.append(
                    _(
                        "%(stage)s already has fixtures: its intake and groups were not "
                        "changed. Change them on the stage page."
                    )
                    % {"stage": stage.name}
                )
            new_meta = kept
        if i == len(rows) - 1:
            # The tick belongs to the last stage only, fixtures or not: the plan can end later.
            result.last = last_round(rows)
            new_meta = {**new_meta, LAST: result.last}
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
    if previous is not None and row.kind != KNOCKOUT:
        data["intake"] = row.intake
        if row.intake == GROUP_TOP:
            data["k"] = row.n
    return data


def _config_values(row: Row) -> dict:
    if row.kind == SWISS:
        return {"swiss_rounds": row.rounds or DEFAULT_SWISS_ROUNDS}
    if row.kind == KNOCKOUT:
        fmt, size = parse_knockout_choice(row.size, third_place_match=third_for(row))
        return {
            "se_bracket_size": size,
            "knockout_format": fmt,
            "third_place_match": plays_third(fmt, size, third_for(row)),
        }
    return {"rr_legs": row.legs}


def plays_third(fmt: str, size: int, third: bool) -> bool:
    """The stored ``third_place_match`` of a knockout: a page playoff plays for third with four
    teams, a final and a small final always does, a bracket as ticked."""
    if fmt == "single_round":
        return False
    if fmt == "page_playoff":
        return size == 4
    return True if fmt == "final_third" else third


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
                _(
                    "%(stage)s already has fixtures: its type and size were not changed. "
                    "Change them on the stage page."
                )
                % {"stage": stage.name}
            )
        return
    if _stage_type(row) != stage.stage_type:
        result.notes.append(
            _(
                "%(stage)s: the type of an existing stage is not changed here. Add a new stage "
                "instead, or change the stage on its page."
            )
            % {"stage": stage.name}
        )
        return
    for key, value in _config_values(row).items():
        if getattr(config, key) != value:
            setattr(config, key, value)
            changes.append(key)
    # The series has no controls for a consolation's chosen source or full place range, nor for
    # a source other than the stage before, which only the stage page sets: those stay.
    chosen = source is not None and config.seed_source_stage_id not in (None, source.pk)
    if config.takes_from_place == 1 and not config.takes_left_out and not chosen:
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
        text = _("%(stage)s: bracket slots not planned (%(reason)s).")
        result.notes.append(text % {"stage": stage.name, "reason": _first(exc)})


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
    unless the stage already has entries or populated fixtures."""
    if first.entries.exists():
        return
    matches = list(first.matches.all())
    if matches and (row.kind != KNOCKOUT or not all(is_planned_row(m) for m in matches)):
        return
    teams = team_order(league)
    if not teams:
        result.notes.append(
            _(
                "No teams yet, so no fixtures were made. Add teams, then open the fixtures and "
                "calendar of the first stage to generate them."
            )
        )
        return
    pairs = snake_groups(teams, row.groups) if row.kind == GROUPS else [(t, None) for t in teams]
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
        text = _("%(stage)s: fixtures not generated (%(reason)s).")
        result.notes.append(text % {"stage": first.name, "reason": _first(exc)})
        return
    result.generated.append(first.name)


# -- copying another league's series ---------------------------------------------------------


@dataclass
class CopyPreview:
    """What "Copy from league" would do, shown before it does it."""

    source: object
    target: object
    replaces: list[str]  # the target's stages now, each with its kind
    copies: list[str]  # the source's stages, each with its kind
    fixtures: int  # matches the target has now: they go with their stages

    @property
    def replaces_line(self) -> str:
        n = len(self.replaces)
        if not n:
            return _("%(league)s has no stages yet; nothing is replaced.") % {
                "league": self.target.abbrev
            }
        text = ngettext(
            "Replaces %(league)s's %(count)s stage: %(stages)s.",
            "Replaces %(league)s's %(count)s stages: %(stages)s.",
            n,
        )
        return text % {
            "league": self.target.abbrev,
            "count": n,
            "stages": ", ".join(self.replaces),
        }


def copy_sources(league) -> list:
    """The leagues the series can be copied from: the other leagues of the tournament of the same
    discipline (a Soccer league copies from Soccer leagues) that have stages."""
    return [
        other
        for other in league.tournament.leagues.filter(league_type=league.league_type)
        .exclude(pk=league.pk)
        .order_by("order", "name")
        if other.stages.exists()
    ]


def row_label(row: Row) -> str:
    """A stage in a few words: ``"Swiss (5 rounds)"``, ``"Final"``."""
    if row.kind == SWISS:
        if not row.rounds:
            return row.name
        text = ngettext("%(stage)s (%(count)s round)", "%(stage)s (%(count)s rounds)", row.rounds)
        return text % {"stage": row.name, "count": row.rounds}
    if row.kind == GROUPS:
        return _("%(stage)s (%(count)s groups)") % {"stage": row.name, "count": row.groups}
    if row.kind == ROUND_ROBIN:
        return _("%(stage)s (round robin)") % {"stage": row.name}
    return row.name


def edited(league, rows: list[Row]) -> bool:
    """Whether posted ``rows`` differ from what the page shows for ``league`` untouched: its
    saved stages, or the pre-filled first row of a league with none."""
    return _plan(rows) != _plan(rows_for(league) or [next_row([])])


def _plan(rows: list[Row]) -> tuple:
    """What Save would store from ``rows``: each row's values for its type, and the tick."""
    return (
        [
            (
                row.stage_id,
                row.name,
                row.kind,
                row.rounds if row.kind == SWISS else None,
                row.legs if row.kind in (ROUND_ROBIN, GROUPS) else None,
                row.groups if row.kind == GROUPS else None,
                (row.size, third_for(row)) if row.kind == KNOCKOUT else None,
                (row.intake, row.n) if i and row.kind != KNOCKOUT else None,
            )
            for i, row in enumerate(rows)
        ],
        last_round(rows),
    )


def copy_preview(source, target) -> CopyPreview:
    return CopyPreview(
        source=source,
        target=target,
        replaces=[row_label(r) for r in rows_for(target)],
        copies=[row_label(r) for r in rows_for(source)],
        fixtures=Match.objects.filter(stage__league=target).count(),
    )


def copy_series(source, target, *, actor=None) -> Result:
    """Replace ``target``'s stages with copies of ``source``'s. Existing fixtures do not stop it
    (the page warned about them); ``apply_series`` refuses a copy that does not fit the target,
    such as a Swiss with more rounds than its teams allow, and the caller's transaction then
    rolls the deletes back. The caller holds the tournament lock inside a transaction."""
    if source.pk == target.pk or source.league_type != target.league_type:
        raise SeriesError(_("A series can only be copied from another league of the same type."))
    rows = [dataclasses.replace(row, stage_id=None, locked=False) for row in rows_for(source)]
    meta = dict(wizard.series_meta(target.tournament))
    for stage in reversed(list(target.stages.order_by("order", "pk"))):
        meta.pop(str(stage.pk), None)
        stage.delete()
    wizard.save_series_meta(target.tournament, meta)
    return apply_series(target, rows, actor=actor)


def plays_final(row: Row) -> bool:
    """Whether a knockout row plays the final: the Final itself, the page playoff (its final is
    inside it) and a bracket that plays through. Nothing follows a final."""
    return shows_third(row)


def last_round_default(rows: list[Row]) -> bool:
    """Whether "This is the last round" starts ticked on the last of ``rows`` (F04, P05a): only
    for a grand final (a knockout that plays the final). Any other plan (a lone Swiss or round
    robin, Semi-finals last, a Swiss after a group phase, ...) is ticked by the host."""
    return bool(rows) and rows[-1].kind == KNOCKOUT and plays_final(rows[-1])


def last_round(rows: list[Row]) -> bool:
    """The last row's "This is the last round" tick: as posted or saved, else the default."""
    if not rows:
        return False
    return rows[-1].last if rows[-1].last is not None else last_round_default(rows)


def plan_complete(stages, meta: dict, entered_groups: dict[int, int]) -> bool:
    """Whether a league's stage plan is complete (the "Plan the stages" to-do): its last stage
    has the "This is the last round" tick. ``stages`` are in order with their ``soccer_config``
    loaded, ``meta`` is the series memory and ``entered_groups`` maps a stage id to the groups
    its entries carry, so this reads nothing more."""
    rows = []
    for stage in stages:
        info = meta.get(str(stage.pk), {})
        groups = _group_count(stage, info, entered_groups.get(stage.pk, 0))
        rows.append(_row(stage, info, groups, first=not rows))
    return last_round(rows)


def next_row(rows: list[Row], team_count: int = 0) -> Row | None:
    """The row "Add stage" suggests after ``rows``, or ``None``: nothing is suggested after a
    stage that plays the final (no round robin, Swiss, semi-finals or quarter-finals after it).
    Only a default: every type stays on offer.

    After a stage that plays one round, the next round (Round of 16, then Quarter-finals, then
    Semi-finals), and after Semi-finals the Final with the third-place tick on; after Swiss or a
    round robin, the knockout ``finals_for`` the teams that stage plays with (``team_count`` is
    the league's teams); after a group phase, a knockout. The new row is named after its type
    (``DEFAULT_NAMES``); the page swaps the name with the type until the host types one.
    """
    if rows and plays_final(rows[-1]):
        return None
    if rows and rows[-1].kind in (SWISS, ROUND_ROBIN):
        size, third = finals_for(team_counts(rows, team_count)[-1])
        return new_row(KNOCKOUT, size=size, third=third)
    if not rows or rows[-1].kind != KNOCKOUT:
        return new_row(KNOCKOUT if rows else SWISS)
    teams = _knockout_teams(rows[-1].size, False)
    if teams <= 4:
        return new_row(KNOCKOUT, size="2", third=True)
    return new_row(KNOCKOUT, size=f"round:{teams // 2}")


def finals_for(team_count: int | None) -> tuple[str, bool]:
    """The knockout suggested after a Swiss or a round robin of ``team_count`` teams, as a
    ``knockout_choices`` value and its third-place tick: up to 5 teams the Final (1st v 2nd), 6
    to 8 the Final with the third-place match (1st v 2nd and 3rd v 4th), more a bracket of 4
    (Semi-finals, Final and third-place match). When the count is not known yet (no teams), the
    bracket of 4."""
    if team_count and team_count <= 5:
        return "2", False
    if team_count and team_count <= 8:
        return "2", True
    return "4", True


def new_row(kind: str, **values) -> Row:
    """A new row of this type, named after the type."""
    return Row(name=DEFAULT_NAMES.get(kind, ""), kind=kind, **values)


def suggested_rounds(team_count: int) -> int:
    """Swiss rounds for ``team_count`` teams: enough to separate them, never a forced rematch."""
    if team_count < 2:
        return DEFAULT_SWISS_ROUNDS
    return max(1, min(math.ceil(math.log2(team_count)) + 1, team_count - 1))


__all__ = [
    "BEST_N",
    "DEFAULT_NAMES",
    "GROUPS",
    "GROUP_TOP",
    "INTAKES",
    "KINDS",
    "KNOCKOUT",
    "LAST",
    "ROUND_ROBIN",
    "SWISS",
    "CopyPreview",
    "Result",
    "Row",
    "SeriesError",
    "apply_series",
    "check",
    "copy_preview",
    "copy_series",
    "copy_sources",
    "count_entries",
    "edited",
    "finals_for",
    "knockout_choices",
    "last_round",
    "last_round_default",
    "new_row",
    "next_row",
    "parse_rows",
    "plan_complete",
    "plays_final",
    "rows_for",
    "shows_third",
    "suggested_rounds",
    "takes",
    "team_counts",
]
