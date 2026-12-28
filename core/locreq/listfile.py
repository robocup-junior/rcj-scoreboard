"""Load a whole list of venue requirements from a file.

The organizers start a tournament's list from last year's: one JSON file with the item list
and the tree of levels, leagues and competition areas with their lines. It loads only into a
tournament that has no list yet. Every league and level gets a "last year's list" copy of what
was loaded.

The file::

    {"label": "2026",
     "types": [{"name": "Furniture", "items": ["Table", {"name": "Goal", "league_specific": true}]}],
     "root": {"name": "RoboCup", "lines": [...], "children": [
       {"kind": "level", "name": "Major", "children": [
         {"kind": "league", "name": "Humanoid Soccer League", "short_name": "HSL",
          "teams": [{"label": "Small", "teams_expected": 12, "members_per_team": "6"}],
          "lines": [{"item": "Table", "quantity": "2", "basis": "team", "place": "team_area",
                     "parts": [{"item": "Chair", "quantity": "4"}]}],
          "children": [{"kind": "area", "name": "S-field", "count": 4, "divisions": ["Small"],
                        "lines": [{"item": "Goal", "quantity": "2", "basis": "area",
                                   "differences": [{"area": "Practice field", "quantity": "1"},
                                                   {"field_no": 2, "not_needed": true}]}],
                        "children": [{"kind": "area", "name": "Practice field"}]}]}]}]}}

A line names its item; an item the ``types`` do not list is added as a league-specific one of
the type "Other". A difference names an area right below the line's own, or with no ``area``
it is for the line's own area and ``field_no`` picks one of them (the line is then counted per
area). A difference the totals would not count is refused. Every other key of a node,
team row, line or difference is the model field of the same name and may be left out.
"""

import json
import math
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction

from core.locreq import snapshots
from core.locreq.models import (
    ReqDifference,
    ReqItem,
    ReqItemType,
    ReqLine,
    ReqNode,
    ReqSnapshot,
    ReqTeamEstimate,
)
from core.locreq.totals import load

MAX_BYTES = 2 * 1024 * 1024
OTHER_TYPE = "Other"

_NODE_KEYS = ("short_name", "count", "count_min", "length_m", "width_m")
_TEAM_KEYS = ("registered_last_season", "teams_min", "teams_expected", "teams_max")
_LINE_KEYS = ("specification", "per_n", "unit", "provider", "priority", "league_specific")
_LINE_NUMBERS = ("quantity", "spare")
_NODE_NUMBERS = ("length_m", "width_m")


class ListFileError(ValueError):
    """The file cannot be loaded; the message says where and why, for the person loading it."""


def parse(raw: bytes) -> dict:
    if len(raw) > MAX_BYTES:
        raise ListFileError(f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ListFileError("The file is not a JSON list file.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("root"), dict):
        raise ListFileError('The file has no "root" level.')
    return data


def _number(value, where: str) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ListFileError(f"{where}: {value!r} is not a number.") from exc


def _flag(value, where: str) -> bool:
    """A yes or no of the file; left out is no. ``bool("false")`` would be yes."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ListFileError(f"{where}: {value!r} is not true or false.")
    return value


def _key(name: str) -> str:
    """What two names are compared by: as on the forms, without the spaces around them and in
    any case."""
    return name.strip().casefold()


def _once(seen: set[str], name: str, where: str) -> None:
    """Refuse a name that is there already."""
    key = _key(name)
    if key in seen:
        raise ListFileError(f"{where}: the name is in the file twice.")
    seen.add(key)


def _checked(obj, where: str, exclude: tuple[str, ...]):
    """Validate without the per-row lookups ``full_clean`` makes; the database checks the rest."""
    if any("\x00" in v for v in vars(obj).values() if isinstance(v, str)):
        raise ListFileError(f"{where}: a text holds a character a list cannot store.")
    for field in obj._meta.concrete_fields:
        value = getattr(obj, field.attname)
        if isinstance(field, models.CharField) and isinstance(value, str):
            setattr(obj, field.attname, value.strip())  # as a form field does
        # Django would cut 1.5 down to 1 without a word.
        fraction = isinstance(value, float) and math.isfinite(value) and not value.is_integer()
        if isinstance(field, models.IntegerField) and (fraction or isinstance(value, bool)):
            raise ListFileError(f"{where}: {value!r} is not a whole number.")
    try:
        obj.clean_fields(exclude=exclude)
        obj.clean()
    except ValidationError as exc:
        raise ListFileError(f"{where}: {' '.join(exc.messages)}") from exc
    except OverflowError as exc:  # 1e400 reads as infinity
        raise ListFileError(f"{where}: a number is too large.") from exc
    try:
        with transaction.atomic():
            obj.save()
    except IntegrityError as exc:
        raise ListFileError(
            f"{where}: it is in the file twice, or a number is out of range."
        ) from exc
    return obj


class _Loader:
    def __init__(self, tournament, user):
        self.tournament = tournament
        self.user = user
        self.items: dict[str, ReqItem] = {}  # by name, in any case
        self.type_names: set[str] = set()
        self.other: ReqItemType | None = None
        self.counts = {"nodes": 0, "lines": 0, "items": 0}
        self.loaded: list[tuple[ReqLine, dict]] = []  # every line and part with its row

    def types(self, rows) -> None:
        for position, row in enumerate(rows or []):
            where = f"Item type {row.get('name', position + 1)!r}"
            _once(self.type_names, row.get("name", ""), where)
            item_type = _checked(
                ReqItemType(
                    tournament=self.tournament, name=row.get("name", ""), position=position
                ),
                where,
                ("tournament",),
            )
            if _key(item_type.name) == _key(OTHER_TYPE):
                self.other = item_type
            for entry in row.get("items", []):
                if isinstance(entry, str):
                    entry = {"name": entry}
                name = entry.get("name", "")
                self._item(item_type, name, _flag(entry.get("league_specific"), f"Item {name!r}"))

    def _item(self, item_type: ReqItemType, name: str, league_specific: bool) -> ReqItem:
        where = f"Item {name!r}"
        if _key(name) in self.items:
            raise ListFileError(f"{where}: the name is in the file twice.")
        item = ReqItem(
            tournament=self.tournament, type=item_type, name=name, league_specific=league_specific
        )
        self.items[_key(name)] = _checked(item, where, ("tournament", "type"))
        self.counts["items"] += 1
        return item

    def item(self, name: str) -> ReqItem:
        if _key(name) in self.items:
            return self.items[_key(name)]
        if self.other is None:
            self.other = _checked(
                ReqItemType(tournament=self.tournament, name=OTHER_TYPE, position=1000),
                f"Item type {OTHER_TYPE!r}",
                ("tournament",),
            )
        return self._item(self.other, name, league_specific=True)

    def node(self, row: dict, parent: ReqNode | None, position: int, path: str) -> ReqNode:
        name = row.get("name", "")
        where = f"{path} / {name}" if path else name or "The root level"
        kind = row.get("kind", ReqNode.Kind.LEVEL) if parent else ReqNode.Kind.LEVEL
        values = {key: row[key] for key in _NODE_KEYS if row.get(key) is not None}
        for key in _NODE_NUMBERS:
            if key in values:
                values[key] = _number(values[key], where)
        node = _checked(
            ReqNode(
                tournament=self.tournament,
                parent=parent,
                kind=kind,
                name=name,
                position=position,
                **values,
            ),
            where,
            ("tournament", "parent", "divisions"),
        )
        self.counts["nodes"] += 1
        self._teams(node, row.get("teams", []), where)
        if row.get("divisions"):
            self._divisions(node, parent, row["divisions"], where)
        first = len(self.loaded)
        for index, line in enumerate(row.get("lines", [])):
            self.line(node, line, None, index, where)
        lines = self.loaded[first:]  # this node's lines and their parts, before those below
        children, names = {}, set()
        for index, child in enumerate(row.get("children", [])):
            _once(names, child.get("name", ""), f"{where} / {child.get('name', '')}")
            children[_key(child.get("name", ""))] = self.node(child, node, index, where)
        for line, line_row in lines:
            for difference in line_row.get("differences", []):
                self._difference(line, difference, node, children, where)
        return node

    def _difference(self, line: ReqLine, row: dict, node: ReqNode, children: dict, where: str):
        where = f"{where}, line {line.item.name!r}, difference"
        target = node
        if row.get("area") is not None:
            named = isinstance(row["area"], str)  # ``true`` is not the area "True"
            target = children.get(_key(row["area"])) if named else None
            if target is None or not target.is_area:
                raise ListFileError(f"{where}: no competition area {row['area']!r} right below.")
        _checked(
            ReqDifference(
                line=line,
                node=target,
                field_no=row.get("field_no", 0),
                quantity=_number(row.get("quantity"), where),
                not_needed=_flag(row.get("not_needed"), where),
                updated_by=self.user,
            ),
            where,
            ("line", "node", "updated_by"),
        )

    def _teams(self, node: ReqNode, rows, where: str) -> None:
        if rows and node.kind != ReqNode.Kind.LEAGUE:
            raise ListFileError(f"{where}: only a league has teams.")
        labels: set[str] = set()
        for position, row in enumerate(rows):
            _once(labels, row.get("label", ""), f"{where}, teams {row.get('label', '')!r}")
            values = {key: row[key] for key in _TEAM_KEYS if row.get(key) is not None}
            # At least <= expected <= at most; a file may give only expected.
            expected = values.get("teams_expected", 0)
            values.setdefault("teams_min", expected)
            values.setdefault("teams_max", expected)
            members = _number(row.get("members_per_team"), where)
            if members is not None:
                values["members_per_team"] = members
            _checked(
                ReqTeamEstimate(node=node, label=row.get("label", ""), position=position, **values),
                f"{where}, teams {row.get('label', '')!r}",
                ("node",),
            )

    def _divisions(self, area: ReqNode, parent: ReqNode, labels, where: str) -> None:
        league = parent
        while league is not None and league.kind != ReqNode.Kind.LEAGUE:
            league = league.parent
        rows = league.team_estimates.all() if league else []
        known = {_key(row.label): row for row in rows}
        missing = [label for label in labels if _key(label) not in known]
        if missing:
            raise ListFileError(f"{where}: the league has no teams row {missing[0]!r}.")
        area.divisions.set([known[_key(label)] for label in labels])

    def line(self, node: ReqNode, row: dict, parent: ReqLine | None, position: int, where: str):
        name = row.get("item", "")
        where = f"{where}, line {name!r}"
        if not name:
            raise ListFileError(f"{where}: a line needs an item.")
        item = self.item(name)
        values = {key: row[key] for key in _LINE_KEYS if row.get(key) is not None}
        values.setdefault("league_specific", item.league_specific)
        for key in _LINE_NUMBERS:
            number = _number(row.get(key), where)
            if number is not None:
                values[key] = number
        if parent is None:
            for key in ("reach", "place", "basis"):
                if row.get(key) is not None:
                    values[key] = row[key]
            if node.is_area:
                values.setdefault("place", ReqLine.Place.AREA)
        line = _checked(
            ReqLine(
                node=node,
                parent=parent,
                item=item,
                position=position,
                created_by=self.user,
                **values,
            ),
            where,
            ("node", "parent", "item", "created_by"),
        )
        self.counts["lines"] += 1
        self.loaded.append((line, row))
        if parent is None:
            for index, part in enumerate(row.get("parts", [])):
                self.line(node, part, line, index, where)
        elif row.get("parts"):
            raise ListFileError(f"{where}: a part cannot have parts of its own.")
        return line


def has_list(tournament) -> bool:
    return ReqNode.objects.filter(tournament=tournament).exists()


def start_empty(tournament) -> ReqNode:
    """The root level alone, named after the tournament."""
    return ReqNode.objects.create(
        tournament=tournament, kind=ReqNode.Kind.LEVEL, name=tournament.name[:120]
    )


@transaction.atomic
def load_file(tournament, data: dict, user) -> dict[str, int]:
    """Create everything ``data`` (from :func:`parse`) describes; all of it or nothing.

    The caller holds the tournament's row lock and has checked :func:`has_list`.
    """
    loader = _Loader(tournament, user)
    try:
        loader.types(data.get("types"))
        loader.node(data["root"], None, 0, "")
    except (AttributeError, TypeError, KeyError, RecursionError) as exc:
        raise ListFileError("The file is not built like a list file.") from exc
    label = str(data.get("label") or "Last year")[:80]
    if "\x00" in label:
        raise ListFileError("The label holds a character a list cannot store.")
    tree = load(tournament)
    for line_pk, node_pk, field_no in tree.differences:
        line, node = tree.lines_by_pk[line_pk], tree.nodes[node_pk]
        if not tree.can_differ(line, node, field_no):
            raise ListFileError(
                f"{tree.owner(line).name}, line {line.item.name!r}, difference: "
                + (f"area {field_no} of {node.name}" if field_no else node.name)
                + " cannot have a number of its own for this line."
            )
    for node, _depth in tree.walk():
        # A league gets lines and team numbers from above even with nothing of its own.
        if node.kind == ReqNode.Kind.LEAGUE or (not node.is_area and tree.lines_of(node)):
            snapshots.take(tree, node, ReqSnapshot.Kind.LAST_YEAR, label, user)
    return loader.counts
