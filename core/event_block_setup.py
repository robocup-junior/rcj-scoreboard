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

    @property
    def id(self) -> str:
        """The form value: unique per spec and day."""
        return f"{self.spec.name}|{self.date.isoformat()}|{self.spec.start:%H:%M}"

    @property
    def label(self) -> str:
        spec = self.spec
        return f"{spec.name}, {self.date:%a %d %b}, {spec.start:%H:%M}-{spec.end:%H:%M}"


def event_days(tournament) -> list[datetime.date]:
    count = (tournament.end_date - tournament.start_date).days + 1
    return [tournament.start_date + datetime.timedelta(days=n) for n in range(max(count, 0))]


def plan_blocks(tournament, template: SetupTemplate | None) -> list[PlannedBlock]:
    """The template's blocks on this tournament's days, with which ones are already there."""
    if template is None:
        return []
    days = event_days(tournament)
    present = list(tournament.event_blocks.filter(leagues__isnull=True))
    planned = []
    for spec in template.blocks:
        for number in day_numbers(spec.day, len(days)):
            date = days[number - 1]
            exists = any(
                b.date == date
                and (
                    (b.name == spec.name and b.starts_at == spec.start)
                    or (spec.kind == EventBlock.Kind.LUNCH and b.kind == EventBlock.Kind.LUNCH)
                )
                for b in present
            )
            planned.append(PlannedBlock(spec, date, exists))
    planned.sort(key=lambda p: (p.date, p.spec.start))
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
                starts_at=spec.start,
                ends_at=spec.end,
                kind=spec.kind,
                grid_after=spec.grid_after,
            )
        )
    return created
