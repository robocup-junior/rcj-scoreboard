"""The catalog league picker: its rows, and saving the ticked leagues."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from core.archive import lock_tournament
from core.league_catalog import BY_KEY, CATALOG, CatalogLeague, catalog_entry_by_name
from core.models import League
from core.setup.apply_template import PRETICKED_LEAGUES, STANDARD_REF
from core.setup.leagues import (
    create_catalog_leagues,
    in_use,
    setup_summary,
    usage_note,
    with_usage,
)


@dataclass
class PickerRow:
    """One catalog league on the picker, with the tournament's matching league if any."""

    entry: CatalogLeague
    league: League | None = None
    # Why the box cannot be changed: the league is in use, or its name is taken.
    blocked: str = ""
    checked: bool = False

    @property
    def disabled(self) -> bool:
        return not self.entry.selectable or bool(self.blocked)

    @property
    def addable(self) -> bool:
        """Whether Add league may create this catalog league: selectable, not there, name free."""
        return self.entry.selectable and self.league is None and not self.blocked

    @property
    def note(self) -> str:
        """Why the box is locked, shown under it."""
        if self.league is not None and not self.entry.selectable:
            return "Edit or delete this league on the dashboard."
        return self.blocked

    @property
    def also_called(self) -> str:
        """Other names for this league, shown beside the catalog name (never matched)."""
        return ", ".join(self.entry.also_called)

    @property
    def abbrev(self) -> str:
        return self.league.abbrev if self.league else self.entry.abbrev

    @property
    def name(self) -> str:
        return self.league.name if self.league else self.entry.name


def picker_rows(tournament, ticked=None) -> tuple[list[PickerRow], list[League]]:
    """Catalog rows plus the tournament's leagues that match no catalog entry.

    A league matches an entry by its ``catalog_key``, or failing that by its name or a
    retired name (ignoring case, see ``core.league_catalog``), or last by the entry's
    code, so a hand-made "Soccer Open" still counts as Soccer Vision.
    ``ticked`` (submitted abbrevs) overrides the stored state of free rows.
    """
    leagues = list(with_usage(tournament.leagues.all()).order_by("order", "name"))
    by_abbrev = {league.abbrev.upper(): league for league in leagues}
    by_name = {league.name.casefold(): league for league in leagues}
    # Rescue, OnStage, Soccer: the order disciplines are listed in everywhere.
    rank = {"rescue": 0, "onstage": 1, "soccer": 2}
    rows = [
        PickerRow(entry)
        for entry in sorted(CATALOG, key=lambda e: rank.get(e.league_type, len(rank)))
    ]
    claimed = set()
    # Strongest evidence first, so a weaker match of an earlier entry cannot steal a league.
    by_key = {league.catalog_key: league for league in leagues if league.catalog_key}
    matchers = (
        lambda row: by_key.get(row.entry.key),
        lambda row: next(
            (
                league
                for league in leagues
                if catalog_entry_by_name(league.name, league.league_type) is row.entry
            ),
            None,
        ),
        lambda row: by_abbrev.get(row.entry.abbrev),
    )
    for match in matchers:
        for row in rows:
            league = match(row)
            if row.league is None and league is not None and league.pk not in claimed:
                row.league = league
                claimed.add(league.pk)
    for row in rows:
        if row.league is not None:
            row.blocked = usage_note(row.league)
        else:
            taken = by_abbrev.get(row.entry.abbrev) or by_name.get(row.entry.name.casefold())
            if taken is not None:
                row.blocked = f"{taken.abbrev} ({taken.name}) already uses this name or abbrev."
        row.checked = row.league is not None
        if ticked is not None and not row.disabled:
            row.checked = row.entry.abbrev in ticked
    custom = [league for league in leagues if league.pk not in claimed]
    return rows, custom


def template_ticks(tournament) -> set[str]:
    """The abbrevs the tournament's setup template ticks while it has no league yet."""
    if tournament.setup_template != STANDARD_REF or tournament.leagues.exists():
        return set()
    return {BY_KEY[key].abbrev for key in PRETICKED_LEAGUES}


@dataclass
class Saved:
    """What :func:`save_leagues` did. With ``errors`` or ``to_confirm`` nothing was written."""

    errors: list[str] = field(default_factory=list)
    #: Unticked leagues that carry setup: ``[(league, [what goes with it, ...]), ...]``.
    to_confirm: list[tuple[League, list[str]]] = field(default_factory=list)
    # Abbrevs of the leagues created and deleted, and of the unticked ones that stay: in use
    # since the page loaded, or added since.
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    unseen: list[str] = field(default_factory=list)


def save_leagues(
    tournament, *, ticked: set[str], shown: set[str], removable: set[str], confirmed: bool
) -> Saved:
    """Create the newly ticked catalog leagues and delete the unticked ones, all or none.

    ``ticked`` holds catalog abbrevs. Disabled boxes are never posted, so the page also posts
    the pks of the leagues it showed (``shown``) and of those whose box was enabled
    (``removable``): only a removable league missing from the ticks is deleted. One locked when
    the page loaded, or added since, is kept. Disabled rows (other apps, leagues in use, taken
    names) never change, whatever is posted. ``confirmed``: the host agreed to lose the setup
    of the leagues that go.
    """
    out = Saved()
    try:
        with transaction.atomic():
            lock_tournament(tournament.pk)
            rows = [row for row in picker_rows(tournament)[0] if row.entry.selectable]
            new = [row for row in rows if row.league is None and row.entry.abbrev in ticked]
            out.errors = [f"Can't add {r.entry.name}: {r.blocked}" for r in new if r.blocked]
            if out.errors:
                return out
            going = []
            for row in rows:
                if row.league is None or row.entry.abbrev in ticked:
                    continue
                if str(row.league.pk) not in shown:
                    out.unseen.append(row.league.abbrev)
                elif str(row.league.pk) in removable:
                    going.append(row)
            if not confirmed:
                parts = [(r.league, setup_summary(r.league)) for r in going if not r.blocked]
                out.to_confirm = [(league, what) for league, what in parts if what]
                if out.to_confirm:
                    return out
            for row in going:
                _delete_or_keep(row, out)
            # After the existing leagues, in catalog order.
            create_catalog_leagues(tournament, [row.entry for row in new])
            out.added = [row.entry.abbrev for row in new]
    except IntegrityError:
        return Saved(
            errors=["Another change to these leagues just happened. Check them and try again."]
        )
    return out


def _delete_or_keep(row: PickerRow, out: Saved) -> None:
    # Lock the row, then recount: a team added since the counts were read must stop the delete.
    if row.blocked:
        out.kept.append(row.league.abbrev)
    elif league := League.objects.select_for_update().filter(pk=row.league.pk).first():
        if in_use(league):
            out.kept.append(league.abbrev)
        else:
            league.delete()
            out.removed.append(league.abbrev)
