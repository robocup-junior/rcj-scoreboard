"""What a receiving stage takes from its source's standings: "places X-Y".

The places are **derived**, never typed: a knockout takes the top ``se_bracket_size``
of its source; a stage ticked "takes the teams the stage before left out"
(``takes_left_out``) takes the next places after what an earlier stage of the same source
takes (Finals 1-4, Consolation 5-8); any other receiver takes everyone. ``derive_places`` works
the pair out and its writers store it in ``SoccerStageConfig.takes_from_place`` /
``takes_to_place``, which every reader (auto-seed, the cut line) still reads. The source's own
standings cut line follows from them.
"""

from dataclasses import dataclass

from core.setup import wizard
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig


def derive_places(*, size, left_out, earlier_to) -> tuple[int, int | None]:
    """``(first, last)`` for a receiver: ``size`` is the knockout size (``None``: not a
    knockout, takes everyone from ``first``); ``earlier_to`` is the last place an earlier stage
    of the same source takes (``None``: none does, or it takes everyone)."""
    first = earlier_to + 1 if left_out and earlier_to else 1
    return first, (first - 1 + size if size else None)


def earlier_cut(stage, source) -> int | None:
    """The last place the nearest earlier stage of ``stage``'s league takes from ``source``."""
    earlier = SoccerStageConfig.objects.filter(
        seed_source_stage=source, stage__league_id=stage.league_id, takes_to_place__isnull=False
    )
    if stage.pk is not None:  # a stage not saved yet is appended after every other
        earlier = earlier.filter(stage__order__lt=stage.order)
    config = earlier.order_by("-stage__order").first()
    return config.takes_to_place if config else None


def places(config) -> tuple[int, int | None]:
    """``(first, last)`` place taken; ``last`` is ``None`` for "every team from ``first``"."""
    if config is None:
        return 1, None
    return (getattr(config, "takes_from_place", None) or 1), getattr(config, "takes_to_place", None)


def places_label(config) -> str:
    first, last = places(config)
    if last is None:
        return "every team" if first == 1 else f"every team from place {first}"
    return f"place {first}" if first == last else f"places {first}-{last}"


def capacity(stage_type, se_bracket_size, config, available) -> int:
    """How many teams a stage takes from its source: places ``first``-``last`` of ``config``
    (the receiving stage's own setting; anything with ``takes_from_place`` / ``takes_to_place``
    attributes, or ``None``). Without a last place a knockout takes its size and any other stage
    every one of the ``available`` candidates from the first place on; a knockout never takes
    more than its size.

    The one capacity rule: auto-seed, the advance preview, the stage form and the series builder
    all read it.
    """
    first, last = places(config)
    wanted = last - first + 1 if last is not None else None
    if stage_type == STAGE_TYPE_SINGLE_ELIM:
        return min(se_bracket_size, wanted) if wanted else se_bracket_size
    return wanted or max(len(available) - (first - 1), 0)


def take(config, rows, capacity):
    """The slice of ranked ``rows`` a stage takes: ``capacity`` rows from the first place."""
    first = places(config)[0]
    return rows[first - 1 : first - 1 + capacity]


def snake_groups(teams: list, count: int) -> list[tuple[object, int]]:
    """``[(team, group number)]``: seeds dealt to groups 1..count and back, so the groups are
    level (seed 1 and seed ``2 * count`` share a group)."""
    out = []
    for i, team in enumerate(teams):
        lap, pos = divmod(i, count)
        out.append((team, pos + 1 if lap % 2 == 0 else count - pos))
    return out


def takes_group_by_group(target) -> bool:
    """Whether ``target`` takes a group phase's teams place by place (the groups' winners, then
    the runners-up, then the best of the next place) instead of from one overall table.

    A knockout always does, whatever is stored for it. Another receiver follows its intake:
    explicit best N uses the overall standings; a stage without a stored intake and ``None`` (no
    target) keep the group order."""
    if target is None or target.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return True
    info = wizard.series_meta(target.league.tournament).get(str(target.pk), {})
    return info.get("intake") != "best_n"


def cut_place(config, capacity) -> int:
    """The last place taken: where the cut line falls in the source standings."""
    return places(config)[0] - 1 + capacity


def cut_receiver(source):
    """The config of the stage whose cut ``source``'s standings show: the one that starts at the
    top (else the first receiver), or ``None`` when no stage takes a fixed number of teams."""
    return (
        SoccerStageConfig.objects.filter(seed_source_stage=source, takes_to_place__isnull=False)
        .order_by("takes_from_place", "stage__order")
        .first()
    )


def cut_for(source) -> int | None:
    """The last place taken by ``cut_receiver``: the cut line on ``source``'s standings."""
    receiver = cut_receiver(source)
    return receiver.takes_to_place if receiver else None


@dataclass(frozen=True)
class CutTable:
    """A table (``standings.Row``s) teams qualify from, with its line. The first ``sure`` places
    qualify, places after ``possible`` do not; between the two it depends on the other groups
    (the best runners-up)."""

    rows: list
    sure: int
    possible: int


def group_lines(cut: int, sizes: dict) -> dict:
    """``{group: (sure, possible)}``: how many teams of each group the first ``cut`` places hold
    when the groups are cut place by place (all winners, then all runners-up, ...). ``sizes`` is
    the number of teams per group; a full group sends nobody more, so the others may."""
    lines = dict.fromkeys(sizes, (0, 0))
    place, left = 1, cut
    while left > 0 and (members := [g for g, size in sizes.items() if size >= place]):
        sure = place if left >= len(members) else place - 1
        lines.update(dict.fromkeys(members, (sure, place)))
        left -= len(members)
        place += 1
    return lines


def cut_tables(receiver, tables) -> dict[int | None, CutTable]:
    """The tables ``receiver`` (a ``cut_receiver``) takes its teams from, by group; under
    ``None`` the overall table, when the groups are not cut one by one. ``tables`` are the
    source's ``standings.StageTables``."""
    cut = receiver.takes_to_place
    if not tables.by_group or not takes_group_by_group(receiver.stage):
        return {None: CutTable(tables.overall, cut, cut)}
    lines = group_lines(cut, {group: len(rows) for group, rows in tables.by_group.items()})
    return {group: CutTable(rows, *lines[group]) for group, rows in tables.by_group.items()}


def second_cut_for(source) -> int | None:
    """The second (dotted) line on ``source``'s standings: the last place taken by the stages
    that take "the teams the stage before left out", when that lies below the first line
    (Finals 1-4, Consolation 5-8: after 8). ``None`` when no such stage exists."""
    first = cut_for(source)
    left_out = SoccerStageConfig.objects.filter(
        seed_source_stage=source, takes_left_out=True, takes_to_place__isnull=False
    ).order_by("-takes_to_place", "stage__order")
    config = left_out.first()
    if first is None or config is None or config.takes_to_place <= first:
        return None
    return config.takes_to_place
