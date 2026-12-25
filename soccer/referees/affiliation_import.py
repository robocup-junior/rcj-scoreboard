"""What new organizations or regions in a team or referee file do to assigned referees: they can
put a referee in conflict with a team of a match still to play, which unassigns them."""

from contextlib import contextmanager

from core.importing import ImportRefused
from soccer.referees.assignments import (
    ALL,
    AffiliationEdit,
    ImportNeedsConfirmation,
    affiliation_conflicts_if,
)


def new_conflicts(rows, stored) -> list[dict]:
    """The assignments the file's update rows would put in conflict, for the preview's tick.
    ``stored`` is the queryset they update: the league's teams or the tournament's referees."""
    updates = [row for row in rows if row.action == "update"]
    if not updates:
        return []

    def write():
        objects = stored.in_bulk(pks)
        for row in updates:
            if (item := objects.get(row.existing_pk)) is None:
                continue
            for name in ("organizations", "regions"):
                setattr(item, name, row.data.get(name, getattr(item, name)))
            item.save()

    pks = [row.existing_pk for row in updates]
    return affiliation_conflicts_if(stored.filter(pk__in=pks), write)


@contextmanager
def settled_conflicts(tournament, *, confirmed: bool):
    """Write the rows of a confirmed import inside this, under the tournament lock: afterwards
    the referees they put in conflict are unassigned (audited with the derived reason), or the
    import is refused when the host has not ``confirmed`` that in the preview."""
    edit = AffiliationEdit(tournament)
    yield
    try:
        edit.settle(ALL if confirmed else ())
    except ImportNeedsConfirmation as exc:
        raise ImportRefused(
            f"Import refused: {exc} Upload the file again and tick the box to unassign "
            "them. No rows were committed."
        ) from None
