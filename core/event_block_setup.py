"""Place a setup template's event blocks on a tournament's days (#310 W3).

The blocks are plain ``EventBlock`` rows, edited afterwards on the Event blocks page. Placing
is idempotent: a block already there (same name, day and start) or a second lunch on a day
that has one is reported as present and never duplicated.
"""

import datetime
from dataclasses import dataclass

from core.models import EventBlock
from core.setup_templates import BlockSpec, SetupTemplate, day_numbers


@dataclass(frozen=True)
class PlannedBlock:
    spec: BlockSpec
    date: datetime.date
    exists: bool
    start: datetime.time  # the spec's time, resolved on this tournament's day
    end: datetime.time

    @property
    def id(self) -> str:
        """The form value: unique per spec and day."""
        return f"{self.spec.name}|{self.date.isoformat()}|{self.start:%H:%M}"

    @property
    def label(self) -> str:
        return f"{self.spec.name}, {self.date:%a %d %b}, {self.start:%H:%M}-{self.end:%H:%M}"


def event_days(tournament) -> list[datetime.date]:
    count = (tournament.end_date - tournament.start_date).days + 1
    return [tournament.start_date + datetime.timedelta(days=n) for n in range(max(count, 0))]


#: The day's start when neither the tournament nor the template gives one.
FALLBACK_DAY_START = datetime.time(9, 0)


def day_start(tournament, template: SetupTemplate) -> datetime.time:
    """The tournament's daily start, else the template's, else 09:00."""
    if tournament.day_starts_at is not None:
        return tournament.day_starts_at
    if template.hours is not None:
        return template.hours[0]
    return FALLBACK_DAY_START


def _resolve(value, origin: datetime.time) -> datetime.time:
    """A clock time as it is, or an offset counted from ``origin`` (the day's start)."""
    if isinstance(value, datetime.timedelta):
        return (datetime.datetime.combine(datetime.date.min, origin) + value).time()
    return value


def plan_blocks(tournament, template: SetupTemplate | None) -> list[PlannedBlock]:
    """The template's blocks on this tournament's days, with which ones are already there.

    A block written as an offset (the opening ceremony, "one hour after the day starts") is
    placed from the tournament's daily start, so it moves with it. The row made from it is an
    ordinary event block, edited afterwards like any other.
    """
    if template is None:
        return []
    days = event_days(tournament)
    origin = day_start(tournament, template)
    present = list(tournament.event_blocks.filter(leagues__isnull=True))
    planned = []
    for spec in template.blocks:
        start, end = _resolve(spec.start, origin), _resolve(spec.end, origin)
        for number in day_numbers(spec.day, len(days)):
            date = days[number - 1]
            exists = any(
                b.date == date
                and (
                    (b.name == spec.name and b.starts_at == start)
                    or (spec.kind == EventBlock.Kind.LUNCH and b.kind == EventBlock.Kind.LUNCH)
                )
                for b in present
            )
            planned.append(PlannedBlock(spec, date, exists, start, end))
    planned.sort(key=lambda p: (p.date, p.start))
    return planned


def create_blocks(tournament, planned: list[PlannedBlock]) -> list[EventBlock]:
    """Create the blocks that do not exist yet, one row at a time (each reaches the audit log).

    The caller holds the tournament lock inside its transaction.
    """
    created = []
    for item in planned:
        if item.exists:
            continue
        spec = item.spec
        created.append(
            EventBlock.objects.create(
                tournament=tournament,
                name=spec.name,
                date=item.date,
                starts_at=item.start,
                ends_at=item.end,
                kind=spec.kind,
                grid_after=spec.grid_after,
            )
        )
    return created
