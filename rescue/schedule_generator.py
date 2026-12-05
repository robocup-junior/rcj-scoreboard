"""Bulk schedule generation for Rescue Line/Maze stages.

Faithful port of the source CMS's ``games_bulk.js: $scope.generateSchedule``
(Bulk Registration -> Generator tab). Two modes:

- ``scrambled`` (default): every team plays every selected map exactly once.
  Fields are parallel lanes; the map/normalization-group a field hosts
  rotates day to day, and teams rotate across fields round to round so each
  team eventually visits every map.
- ``fixedMap``: every field hosts the same map/normalization group within a
  round. Fields are purely parallel execution lanes; the map changes only
  round to round, identically for every field.

This module is pure (no Django ORM writes) so the two-step preview/commit
flow used by the view can render a ``GeneratedRun`` preview before anything
is persisted, matching the source CMS's "Generate Schedule" -> "Execution"
split and the CatiGoal-import preview/commit pattern already used elsewhere
in this app.

``slot_minutes`` gives each round its own run length: a team's whole slot, so a round's runs
follow back to back. ``fit`` (optional) is asked, before the runs of one start time are placed,
for the earliest start at or after the cursor where those ``(team, field)`` pairs fit; with
``None`` the times are the plain grid. After every round but a day's last the next one starts
``break_minutes`` later, rounded up to 5 minutes; ``fit`` then moves it past an Avoid item, so
Avoid time and break never stack.

``map_change_minutes`` (a stage with fewer fields than maps) changes how the days are cut. Without
it every day plays one map per field, so the rounds are split into ``ceil(rounds / fields)``
days (changing a field's map takes time, which the day's night gives). With it the generator no
longer cuts days: it plays as many rounds as the calendar's hours allow, and ``fit`` carries the
rest to the next morning. A round that puts another map on a field than that field's previous
round starts at least ``max(break, map_change_minutes)`` after the previous round's end.

Scrambled gives every team every map once, whatever the field and map counts. When the fewer of
the two divides the larger (4 fields and 4 or 2 maps, 2 fields and 4 maps) the day rotation does it:
one map per field per day, the teams moving over the fields. Otherwise (2 fields and 3 maps, 4
fields and 3 maps) the maps are dealt to the teams' columns (column ``c`` plays map ``(round + c) %
maps`` in a round) and the columns move one field on each round: the fields as evenly as possible,
and a field changes its map between rounds (give ``map_change_minutes`` for the time that takes,
see ``fields_change_maps``). The normalization group is then the map's number.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

SCHEDULE_MODE_SCRAMBLED = "scrambled"
SCHEDULE_MODE_FIXED_MAP = "fixedMap"

#: Source CMS special-cases the common "4 fields over 2 days" shift pattern
#: with a fixed table rather than the general ``(day + round) % fields``
#: formula (``games_bulk.js:222-227``). Preserved verbatim for parity.
_FOUR_FIELD_TWO_DAY_SHIFTS = [
    [0, 3, 1, 2],
    [2, 0, 1, 3],
]


@dataclass(frozen=True)
class GeneratedRun:
    round_name: str
    team_name: str
    map_name: str
    field_name: str
    start_time: datetime
    normalization_group: int


def needs_map_rotation(num_fields: int, num_maps: int) -> bool:
    """Whether Scrambled must deal the maps to the columns: the fewer of fields and maps does not
    divide the larger. When it does, the day rotation (one map per field per day, or a map per
    field when there are more fields) shows every team every map once."""
    low, high = sorted((num_fields, num_maps))
    return low > 0 and high % low != 0


def fields_change_maps(num_fields: int, num_maps: int) -> bool:
    """Whether a field hosts another map from one round to the next in Scrambled (so the map
    change time matters): always, but with at least as many fields as maps that divide evenly,
    where each field keeps its map."""
    return (
        num_fields > 0
        and num_maps > 0
        and not (num_fields >= num_maps and num_fields % num_maps == 0)
    )


def _after(moment: datetime, delta: timedelta) -> datetime:
    """``moment`` plus ``delta`` of elapsed time. Aware values step in UTC so a
    slot never repeats or skips an hour across a DST change; plain ``+`` on a
    ``ZoneInfo`` datetime adds wall-clock time instead."""
    if moment.tzinfo is None:
        return moment + delta
    return (moment.astimezone(UTC) + delta).astimezone(moment.tzinfo)


def _up_to_five(moment: datetime) -> datetime:
    """``moment`` rounded up to the next multiple of 5 minutes (an exact multiple stays)."""
    past = timedelta(
        minutes=moment.minute % 5, seconds=moment.second, microseconds=moment.microsecond
    )
    return _after(moment, timedelta(minutes=5) - past) if past else moment


def generate_schedule(
    *,
    teams: list[str],
    rounds: list[str],
    fields: list[str],
    maps: list[str],
    days: int | None = None,
    slot_minutes: Sequence[int],
    break_minutes: int,
    start_time: datetime,
    schedule_mode: str = SCHEDULE_MODE_SCRAMBLED,
    require_maps: bool = True,
    rng: random.Random | None = None,
    fit: Callable[[datetime, timedelta, list[tuple[str, str]]], datetime] | None = None,
    map_change_minutes: int | None = None,
) -> list[GeneratedRun]:
    """Return the generated run list. Callers must run
    :func:`validate_schedule_inputs` first (also invoked here defensively).

    ``teams`` is shuffled (via ``rng``, defaulting to the module-level
    ``random``) before being dealt round-robin into ``len(fields)`` columns,
    like the source generator. Unlike it, the teams run in the same order in every round:
    each column's teams keep their slots and the columns move from field to field.

    ``require_maps=False`` (Rescue Simulation stages, which have no map
    concept -- source: ``models/simRun.js`` carries no ``map`` field)
    skips every map-related validation/pairing; every generated run's
    ``map_name`` is simply ``""``.
    """
    validate_schedule_inputs(
        teams=teams,
        rounds=rounds,
        fields=fields,
        maps=maps,
        slot_minutes=slot_minutes,
        require_maps=require_maps,
    )
    rng = rng or random.Random()

    num_fields = len(fields)
    num_rounds = len(rounds)
    if days is None:
        days = -(-num_rounds // num_fields)
    rounds_per_day = -(-num_rounds // days)
    cut_days = map_change_minutes is None

    shuffled_teams = list(teams)
    rng.shuffle(shuffled_teams)

    columns: list[list[str]] = [[] for _ in range(num_fields)]
    for idx, team in enumerate(shuffled_teams):
        columns[idx % num_fields].append(team)

    runs: list[GeneratedRun] = []
    start = start_time
    original_hour, original_minute = start_time.hour, start_time.minute
    day = start_time  # the planned day; ``fit`` may push its last round into the next one

    # The fields and the maps do not divide into each other (2 fields and 3 maps, 4 fields and
    # 3 maps): the day rotation cannot show every team every map, so the maps are dealt to the
    # columns instead (a Latin rectangle: column ``c`` plays map ``(round + c) % maps`` in a
    # round).
    rotate_maps = (
        schedule_mode == SCHEDULE_MODE_SCRAMBLED
        and bool(maps)
        and needs_map_rotation(num_fields, len(maps))
    )

    def shift_of(r: int) -> int:
        """How far the columns are moved over the fields in round ``r``: field ``idx`` hosts
        column ``(idx + shift) % fields``."""
        if rotate_maps:
            return r % num_fields
        day_count = r // rounds_per_day  # the day the map rotation is on (not always a real day)
        if num_fields == 4 and days == 2:
            table = _FOUR_FIELD_TWO_DAY_SHIFTS[day_count] if day_count < 2 else None
            return table[r % num_fields] if table else r % num_fields
        return (day_count + r) % num_fields

    def map_of(r: int, idx: int) -> tuple[int, str]:
        """The normalization group and map the field ``idx`` hosts in round ``r``."""
        if schedule_mode == SCHEDULE_MODE_FIXED_MAP:
            return r + 1, maps[r] if maps else ""
        if rotate_maps:
            number = (r + (idx + shift_of(r)) % num_fields) % len(maps)
            return number + 1, maps[number]
        norm_id = idx + 1 + num_fields * (r // rounds_per_day)
        return norm_id, maps[(norm_id - 1) % len(maps)] if maps else ""

    for r in range(num_rounds):
        # A team keeps its slot (its place in the round) every round: the column of teams it was
        # dealt into never changes, only the field that column plays on (``shift_count``).
        shift_count = shift_of(r)

        shifted_columns = columns[shift_count:] + columns[:shift_count]
        max_len = max((len(c) for c in columns), default=0)

        length = timedelta(minutes=slot_minutes[r])
        for slot in range(max_len):
            occupied = [
                (idx, shifted_columns[idx][slot])
                for idx in range(num_fields)
                if slot < len(shifted_columns[idx]) and shifted_columns[idx][slot]
            ]
            if fit is not None and occupied:
                start = fit(start, length, [(team, fields[idx]) for idx, team in occupied])
            for idx, team_name in occupied:
                norm_id, map_name = map_of(r, idx)

                runs.append(
                    GeneratedRun(
                        round_name=rounds[r],
                        team_name=team_name,
                        map_name=map_name,
                        field_name=fields[idx],
                        start_time=start,
                        normalization_group=norm_id,
                    )
                )
            start = _after(start, length)

        is_last_round_of_day = cut_days and (r + 1) % rounds_per_day == 0
        is_last_round_overall = r == num_rounds - 1
        if not is_last_round_of_day:
            gap = break_minutes
            if (
                map_change_minutes is not None
                and not is_last_round_overall
                and any(map_of(r + 1, i)[1] != map_of(r, i)[1] for i in range(num_fields))
            ):
                gap = max(break_minutes, map_change_minutes)
            start = _up_to_five(_after(start, timedelta(minutes=gap)))
        elif not is_last_round_overall:
            # The morning after the planned day, or, when the calendar pushed the round that far
            # (its hours ended), after that round and the usual break: the field still has to be
            # cleared. A new day needs no map change time: the night covers it.
            morning = (day + timedelta(days=1)).replace(
                hour=original_hour, minute=original_minute, second=0, microsecond=0
            ) + timedelta(hours=1)
            start = day = max(morning, _up_to_five(_after(start, timedelta(minutes=break_minutes))))
            if start.tzinfo is not None:
                # The wall-clock target can fall in a spring-forward gap; a
                # UTC round trip moves it to the real instant the stored run
                # will have, so the preview and the saved run agree.
                start = start.astimezone(UTC).astimezone(start.tzinfo)

    return runs


def validate_schedule_inputs(
    *,
    teams: list[str],
    rounds: list[str],
    fields: list[str],
    maps: list[str],
    slot_minutes: Sequence[int] | None = None,
    require_maps: bool = True,
) -> None:
    """Raise :class:`ValueError` with the same messages as the source CMS's
    client-side checks (``games_bulk.js:117-164``)."""
    if not teams or not rounds or not fields:
        raise ValueError("Please select at least one team, one round and one field.")
    if require_maps:
        if not maps:
            raise ValueError("Please select at least one map.")
        if len(rounds) != len(maps):
            raise ValueError("Number of selected rounds must match number of selected maps.")
    if slot_minutes is not None and len(slot_minutes) != len(rounds):
        raise ValueError("Give one run length per round.")
