"""The Reminders panels: which level a reminder rule is set at, what is in effect there now,
what a change would do in words, and the write.

The calendar's panel (a selection of items) and the Reminders step of the settings page (one
category) both ask first *which level am I changing?* (:class:`Level`): the selected items only,
a team, a league, a discipline or the whole tournament. A change writes ``ReminderRule`` rows
(``core.notifications.reminders``): one per selected item at the items level, one per category of
the selection at the others.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from functools import cached_property

from core.ids import parse_pk
from core.models import Team, TeamEvent, tournament_tz
from core.notifications import items as item_providers
from core.notifications import reminders
from core.notifications.models import ReminderRule
from core.roles import Sport
from core.team_events.categories import label_map
from core.text import counted

REPLACE, ADD, REMOVE = "replace", "add", "remove"
VERBS = (REPLACE, ADD, REMOVE)

#: calendar key kind -> the item's ``rule_key`` prefix
RULE_PREFIX = {"match": "soccer.match", "event": "event", "run": "rescue.run"}

#: The levels that name one place, and what to say when it is not one of the tournament.
PLACES = {
    "team": "Choose a team of this tournament.",
    "league": "Choose a league of this tournament.",
    "discipline": "Choose Soccer, Rescue or OnStage.",
}
#: What a value of the ``mode="where"`` tree starts with, per level.
TREE_PREFIXES = {"d:": "discipline", "l:teams:": "league", "t:": "team"}


@dataclass(frozen=True)
class Level:
    """Where a reminder rule applies: ``items``, or a place (``team``, ``league``,
    ``discipline``, ``tournament``). A team also carries its league and discipline, a league its
    discipline, because the rules of those reach it too."""

    type: str
    name: str = "the tournament"
    discipline: str = ""
    league_id: int | None = None
    team_id: int | None = None

    @classmethod
    def of(cls, tournament, kind, key) -> Level | None:
        """The ``team``, ``league`` or ``discipline`` that ``key`` names, if the tournament has it."""
        if kind == "discipline":
            if key not in Sport.values:
                return None
            return cls(kind, Sport(key).label, key)
        if kind == "league":
            league = tournament.leagues.filter(pk=parse_pk(key)).first()
            return league and cls(kind, league.name, league.league_type, league.pk)
        team = (
            Team.objects.filter(pk=parse_pk(key), league__tournament=tournament)
            .select_related("league")
            .first()
        )
        return team and cls(kind, team.name, team.league.league_type, team.league_id, team.pk)

    @classmethod
    def from_json(cls, tournament, raw) -> Level:
        """The level the calendar posts, in the shape of :attr:`as_json`; a
        ``ReminderError`` when there is no such place."""
        raw = raw if isinstance(raw, dict) else {}
        kind = str(raw.get("type"))
        if kind in ("items", "tournament"):
            return cls(kind)
        if kind not in PLACES:
            raise reminders.ReminderError("Choose which level to change.")
        level = cls.of(tournament, kind, raw.get(kind))
        if level is None:
            raise reminders.ReminderError(PLACES[kind])
        return level

    @classmethod
    def from_tree(cls, tournament, value) -> Level:
        """The level a value of the ``mode="where"`` tree stands for: ``everyone`` (the
        tournament), ``d:<discipline>``, ``l:teams:<league>`` or ``t:<team>``."""
        value = str(value or "everyone")
        if value == "everyone":
            return cls("tournament")
        for prefix, kind in TREE_PREFIXES.items():
            if value.startswith(prefix):
                level = cls.of(tournament, kind, value.removeprefix(prefix))
                if level is not None:
                    return level
        raise reminders.ReminderError(
            "Choose one place in the tree: the tournament, Soccer, Rescue or OnStage, "
            "a league or a team."
        )

    @property
    def as_json(self) -> dict:
        return {"type": self.type, **self._key}

    @property
    def _key(self) -> dict:
        """What names the place: a team rule sets no league, a league rule no discipline."""
        return {
            "team": {"team": self.team_id},
            "league": {"league": self.league_id},
            "discipline": {"discipline": self.discipline},
        }.get(self.type, {})

    def selectors(self, category: str) -> dict:
        """The selectors of the rule for ``category`` here (every one, set or not)."""
        key = self._key
        return {
            "category": category,
            "discipline": key.get("discipline", ""),
            "league_id": key.get("league"),
            "team_id": key.get("team"),
            "item_key": "",
        }

    def target(self, category: str) -> reminders.Target:
        """What the rules in force here for ``category`` are matched against."""
        return reminders.Target(category, self.discipline, self.league_id, self.team_id)

    def covers(self, item, teams) -> bool:
        """``item``, which concerns the ``teams`` ids, is reached by a rule set here."""
        if self.type == "team":
            return self.team_id in teams
        if self.type == "league":
            return item.league_id == self.league_id
        return self.type != "discipline" or item.discipline == self.discipline

    def keeps_own(self, rule) -> bool:
        """``rule`` sits under this level and wins over a rule set here."""
        below = reminders.level(rule)
        if self.type == "team":
            return below == "item" and rule.team_id in (None, self.team_id)
        if self.type == "league" and below == "team":
            return rule.league_id in (None, self.league_id)
        return below in ("team", "item")

    @property
    def of_place(self) -> str:
        """ " of Soccer Entry"; empty for the tournament, which needs no naming."""
        return "" if self.type == "tournament" else f" of {self.name}"


# -- the selection -----------------------------------------------------------------------------


@dataclass
class Sel:
    """One selected calendar item as the reminder rules see it. The Reminders step selects a
    category without an item: ``Sel(category=...)``."""

    key: str = ""  # calendar key, "match:12"
    rule_key: str = ""  # "soccer.match:12"
    category: str = ""
    discipline: str = ""
    league_id: int | None = None
    name: str = ""

    @property
    def target(self) -> reminders.Target:
        return reminders.Target(self.category, self.discipline, self.league_id, None, self.rule_key)


def scope_target(event) -> tuple[str, int | None]:
    """``(discipline, league id)`` of an event whose scope names exactly one league or one
    discipline; ``("", None)`` when it names several or none."""
    leagues = {lg.pk: lg for lg in event.leagues.all()}
    for team in event.teams.all():
        leagues.setdefault(team.league_id, team.league)
    disciplines = event.discipline_list
    if len(leagues) == 1 and not disciplines:
        league = next(iter(leagues.values()))
        return league.league_type, league.pk
    if not leagues and len(disciplines) == 1:
        return disciplines[0], None
    return "", None


def selection(tournament, keys, *, published_only=False) -> list[Sel]:
    """The items behind calendar keys (``match:12``, ``event:3``, ``run:5``); unknown keys are
    dropped."""
    from soccer.models import Match

    wanted: dict[str, list[int]] = {"match": [], "event": [], "run": []}
    for raw in keys:
        kind, _, ident = str(raw).partition(":")
        if kind in wanted and (pk := parse_pk(ident)) is not None:
            wanted[kind].append(pk)
    out = []
    for match in Match.objects.filter(
        pk__in=wanted["match"], stage__league__tournament=tournament
    ).select_related("stage__league"):
        league = match.stage.league
        out.append(
            Sel(
                f"match:{match.pk}",
                f"{RULE_PREFIX['match']}:{match.pk}",
                reminders.MATCH,
                league.league_type,
                league.pk,
                match.code or f"match {match.pk}",
            )
        )
    events = TeamEvent.objects.filter(
        pk__in=wanted["event"], tournament=tournament
    ).prefetch_related("leagues", "teams__league")
    if published_only:
        from core.team_events.display import published_view

        events = published_view(events.filter(published_at__isnull=False))
    for event in events:
        discipline, league_id = scope_target(event)
        out.append(
            Sel(
                f"event:{event.pk}",
                f"{RULE_PREFIX['event']}:{event.pk}",
                event.kind,
                discipline,
                league_id,
                event.name,
            )
        )
    from core.models import Stage
    from rescue.models import RescueRun

    for run in RescueRun.objects.filter(
        pk__in=wanted["run"], stage__league__tournament=tournament
    ).select_related("stage__league"):
        out.append(
            Sel(
                f"run:{run.pk}",
                f"{RULE_PREFIX['run']}:{run.pk}",
                reminders.MATCH,
                "rescue",
                run.stage.league_id,
                f"Rescue run {run.reference}"
                + (" (draft)" if run.stage.status == Stage.Status.DRAFT else ""),
            )
        )
    order = {k: i for i, k in enumerate(keys)}
    return sorted(out, key=lambda s: order.get(s.key, 0))


def _counted_items(tournament) -> dict:
    """What a level counts for the "(N)" in the panel: per rule key, one item and every team it
    concerns (a match is one rule key, and it counts for both of its teams).

    Notifications only concern published matches, but a reminder rule is set up before the
    schedule is published: placed matches that are not published yet count too, so a league
    with 72 placed matches does not read "(0)". A match with no team yet counts for nobody, as
    after Publish. The runs of Rescue stages that are still drafts count too, marked
    ``extra["draft"]``; their teams get no reminder until the stage opens
    (``rescue.notices.runs_with_a_team``)."""
    from core.visibility import Visibility
    from rescue.notices import run_item, runs_with_a_team
    from soccer.models import Match

    counted = {}
    teams: dict[str, set] = {}
    for it in item_providers.all_items(tournament):
        key = it.rule_key or it.key
        counted.setdefault(key, it)
        teams.setdefault(key, set()).add(it.team_id)
    placed = (
        Match.objects.filter(
            stage__league__tournament=tournament, is_bye=False, scheduled_start__isnull=False
        )
        .exclude(home_team__isnull=True, away_team__isnull=True)
        .exclude(visibility=Visibility.PUBLISHED)
        .select_related("stage__league")
    )
    for match in placed:
        rule_key = f"{RULE_PREFIX['match']}:{match.pk}"
        counted.setdefault(
            rule_key,
            item_providers.Item(
                key=rule_key,
                scope=("team", match.home_team_id or match.away_team_id),
                title="",
                start=match.scheduled_start,
                fp={},
                category=reminders.MATCH,
                discipline="soccer",
                league_id=match.stage.league_id,
                rule_key=rule_key,
            ),
        )
        teams.setdefault(rule_key, set()).update((match.home_team_id, match.away_team_id))
    for run in runs_with_a_team(tournament, drafts=True):
        it = run_item(run)
        it.extra["draft"] = True
        counted.setdefault(it.rule_key, it)
        teams.setdefault(it.rule_key, set()).add(run.team_id)
    return {key: (it, teams[key] - {None}) for key, it in counted.items()}


def _count_words(count: int, drafts: int) -> str:
    """``(5)``, or ``(5, 2 in draft stages)`` when some of them are runs of draft Rescue stages."""
    if not drafts:
        return f"({count})"
    return f"({count}, {drafts} in {'a draft stage' if drafts == 1 else 'draft stages'})"


# -- reading the rows ------------------------------------------------------------------------


def parse_entries(rows, tz) -> list[dict]:
    """The posted rows as stored entries. A row is a number of minutes, ``{"before": minutes}``
    or ``{"at": "2026-11-07T07:30"}`` (in ``tz``, or with an offset; a blank one is ignored). A
    bad row raises ``ReminderError``."""
    before, at = set(), set()
    for row in rows or []:
        if isinstance(row, dict) and "at" in row:
            if raw := str(row["at"] or "").strip():
                at.add(_moment(raw, tz))
            continue
        value = row.get("before") if isinstance(row, dict) else row
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise reminders.ReminderError(
                "A reminder is a whole number of minutes before the start."
            )
        if value > reminders.MAX_MINUTES:
            raise reminders.ReminderError("A reminder can reach at most 14 days back.")
        before.add(value)
    if max(len(before), len(at)) > reminders.MAX_REMINDERS_PER_RULE:
        raise reminders.ReminderError(
            f"At most {reminders.MAX_REMINDERS_PER_RULE} reminders per rule."
        )
    return reminders.as_entries(before, sorted(at))


def _moment(raw: str, tz) -> datetime.datetime:
    try:
        moment = datetime.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise reminders.ReminderError(
            "A fixed reminder is a date and a time, like 2026-11-07T07:30."
        ) from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=tz)


def _changed(current: list[dict], verb: str, entries: list[dict]) -> list[dict]:
    """``current`` after ``verb``."""
    if verb == REMOVE:
        return []
    if verb == REPLACE:
        return entries
    both = [*current, *entries]
    return reminders.as_entries(reminders.befores(both), reminders.fixed_times(both))


# -- the panel --------------------------------------------------------------------------------


class ReminderPanel:
    """The reminder rules of one tournament as a panel shows and changes them, on one reading:
    make a new one to see what a write did."""

    def __init__(self, tournament):
        self.tournament = tournament
        self.tz = tournament_tz(tournament)

    @cached_property
    def rules(self) -> list:
        return reminders.load_rules(self.tournament)

    @cached_property
    def step_rules(self) -> list:
        """The saved rules, with the suggested ones while no tournament-level rule is saved."""
        if any(reminders.level(rule) == "tournament" for rule in self.rules):
            return self.rules
        return [*self.rules, *reminders.suggested_rules(self.tournament)]

    @cached_property
    def labels(self) -> dict[str, str]:
        return label_map(self.tournament)

    @cached_property
    def _items(self) -> dict:
        return _counted_items(self.tournament)

    # in words

    def words(self, entries) -> str:
        """``15 minutes, 5 minutes before and a reminder at Sat 07:30 CET``, or ``none``."""
        before = ", ".join(reminders.describe(m) for m in reminders.befores(entries))
        parts = [f"{before} before"] if before else []
        parts += [self._at_words(moment) for moment in reminders.fixed_times(entries)]
        return " and ".join(parts) or "none"

    def _at_words(self, moment) -> str:
        return f"a reminder at {moment.astimezone(self.tz):%a %H:%M %Z}"

    def at_rows(self, entries) -> list[str]:
        """The fixed times as the ``datetime-local`` values the rows edit (``2026-11-07T07:30``)."""
        return [
            f"{moment.astimezone(self.tz):%Y-%m-%dT%H:%M}"
            for moment in reminders.fixed_times(entries)
        ]

    def _now(self, effective) -> str:
        return f"{self.words(effective.reminders)} (from {effective.source})"

    def _every(self, categories) -> str:
        return " and ".join(f"every {self.labels.get(c, c)}" for c in categories)

    def _in_effect(self, targets: dict) -> dict:
        """What is in effect for the ``{category: target}``, and the rows of the first one."""
        found = {
            c: reminders.effective_with_source(self.rules, target) for c, target in targets.items()
        }
        first = next(iter(found.values()), reminders.Effective([], None, []))
        return {
            "now": " · ".join(
                f"{self.labels.get(c, c)}: {self._now(eff)}" for c, eff in found.items()
            ),
            "rows": first.befores,
            "at": self.at_rows(first.reminders),
        }

    def _count(self, level: Level, categories) -> tuple[int, int]:
        """``(items, of them in draft Rescue stages)`` that ``level`` covers in ``categories``."""
        covered = [
            it
            for it, teams in self._items.values()
            if it.category in categories and level.covers(it, teams)
        ]
        return len(covered), sum(bool(it.extra.get("draft")) for it in covered)

    # what a panel shows

    def selected(self, sel: list[Sel]) -> dict:
        """The calendar's panel: the selection by category and the levels it touches, each with
        what is in effect now and how many items it covers."""
        order = [*self.labels, *sorted({s.category for s in sel} - self.labels.keys())]
        by_category = {c: [s for s in sel if s.category == c] for c in order}
        by_category = {c: found for c, found in by_category.items() if found}
        first_targets = {}
        for s in sel:
            first_targets.setdefault(s.category, s.target)
        return {
            "selected": len(sel),
            "categories": [
                {
                    "category": c,
                    "label": self.labels.get(c, c),
                    "count": len(found),
                    "items": [{"key": s.key, "name": s.name} for s in found[:12]],
                }
                for c, found in by_category.items()
            ],
            "levels": [
                {
                    "id": "items",
                    "type": "items",
                    "label": f"Selected items ({len(sel)}): only these",
                    **self._in_effect(first_targets),
                },
                *(self._level_row(lv, by_category) for lv in _levels_of(self.tournament, sel)),
            ],
            "cannot": [],
            "reminder_token": reminders.edit_token(self.tournament, self.rules),
        }

    def _level_row(self, level: Level, categories) -> dict:
        count, drafts = self._count(level, categories)
        name = "The tournament" if level.type == "tournament" else level.name
        key = level.as_json
        return {
            "id": ":".join(str(part) for part in key.values()),
            **key,
            "label": f"{name}: {self._every(categories)} {_count_words(count, drafts)}",
            "count": count,
            "draft": drafts,
            **self._in_effect({c: level.target(c) for c in categories}),
        }

    def step(self, level: Level, category: str) -> dict:
        """What the Reminders step shows for ``category`` at ``level``: the live line, what is in
        effect now and from where, and the rows to start the editor from."""
        if category not in self.labels:
            raise reminders.ReminderError("Choose a calendar item category.")
        eff = reminders.effective_with_source(self.step_rules, level.target(category))
        count, drafts = self._count(level, [category])
        return {
            "level": level.as_json,
            "category": category,
            "label": self.labels[category],
            "count": count,
            "draft": drafts,
            "line": f"{self._every([category])}{level.of_place} {_count_words(count, drafts)}",
            "now": self._now(eff),
            "rows": eff.befores,
            "at": self.at_rows(eff.reminders),
        }

    # what a change would do

    def describe(self, level: Level, sel: list[Sel], verb: str, entries: list[dict]) -> list[str]:
        """Bullets for what a change would do, from the reminders in effect before and after."""
        if level.type == "items":
            return self._describe_items(sel, verb, entries)
        categories = sorted({s.category for s in sel})
        every = self._every(categories) + level.of_place
        if verb == REMOVE:
            lines = [f"remove every reminder for {every}; they fall back to nothing"]
        elif verb == REPLACE:
            lines = [f"set {self.words(entries)} for {every}"]
            for c in categories:
                now = reminders.effective_with_source(self.step_rules, level.target(c)).befores
                lines += [
                    f"disable the {reminders.describe(m)} reminder for "
                    f"{self.labels.get(c, c)}{level.of_place}"
                    for m in now
                    if m not in reminders.befores(entries)
                ]
        else:
            lines = [f"add {added} for {every}" for added in self._each(entries)]
        own = sum(level.keeps_own(rule) for rule in self.step_rules)
        if own:
            lines.append(f"{counted(own, 'item')} or teams with their own reminders keep them")
        return lines

    def _describe_items(self, sel, verb, entries) -> list[str]:
        selected = f"the {counted(len(sel), 'selected item')}"
        if verb == REMOVE:
            return [
                f"remove every reminder of {selected}; they fall back to nothing, "
                "not to the default"
            ]
        now = {tuple(reminders.effective_with_source(self.rules, s.target).befores) for s in sel}
        if verb == REPLACE:
            same = now == {tuple(reminders.befores(entries))}
            lines = [
                f"replace the reminders of {selected} with {self.words(entries)}"
                + (" (no change yet)" if same else "")
            ]
        else:
            lines = [f"add {added} for {selected} only" for added in self._each(entries)]
            if len(now) == 1 and now != {()}:
                lines.append(f"keep {self.words(reminders.as_entries(*now))}")
        floors = {m for s in sel for m in reminders.minimum_above(self.rules, s.target)}
        if floors:
            floor = ", ".join(reminders.describe(m) for m in sorted(floors, reverse=True))
            lines.append(f"the {floor} floor from a level above stays")
        return lines

    def _each(self, entries) -> list[str]:
        return [
            *(f"a reminder {reminders.describe(m)} before" for m in reminders.befores(entries)),
            *(self._at_words(moment) for moment in reminders.fixed_times(entries)),
        ]

    # the write

    def apply(self, level: Level, sel: list[Sel], verb: str, entries: list[dict], user) -> int:
        """Write the rules; returns how many. ``replace`` and ``add`` need at least one entry.
        An item starts from what is in effect for it, a place from its own rule if it has one.
        ``remove`` also clears the rule's own minimum."""
        if verb not in VERBS:
            raise reminders.ReminderError("Choose Replace, Add or Remove.")
        if not sel:
            raise reminders.ReminderError("Select something first.")
        if verb != REMOVE and not entries:
            raise reminders.ReminderError("Add at least one reminder, or use Remove all.")
        if level.type == "items":
            places = [
                ({**level.selectors(""), "item_key": s.rule_key}, s.target)
                for s in {s.rule_key: s for s in sel}.values()
            ]
        else:
            places = [
                (level.selectors(c), level.target(c)) for c in sorted({s.category for s in sel})
            ]
        for selectors, target in places:
            rule = next(
                (r for r in self.rules if all(getattr(r, k) == v for k, v in selectors.items())),
                None,
            )
            if rule is None or level.type == "items":
                current = reminders.resolve(self.rules, target)
            else:
                current = rule.reminders
            rule = rule or ReminderRule(tournament=self.tournament, **selectors)
            rule.reminders, rule.set_by = _changed(current, verb, entries), user
            if verb == REMOVE:
                rule.minimum = []
            rule.save()
        return len(places)


def _levels_of(tournament, sel: list[Sel]) -> list[Level]:
    """The places ``sel`` touches: its leagues, its disciplines, the tournament."""
    leagues = sorted({s.league_id for s in sel} - {None})
    disciplines = sorted({s.discipline for s in sel} - {""})
    return [
        *(Level.of(tournament, "league", pk) for pk in leagues),
        *(Level.of(tournament, "discipline", value) for value in disciplines),
        Level("tournament"),
    ]
