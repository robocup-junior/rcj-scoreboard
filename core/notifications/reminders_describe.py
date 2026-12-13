"""The calendar's Reminders panel (P-C13, REM-B b): which levels a selection touches, what is in
effect now, what a change would do in words, and the write.

The panel asks one question first: *which level am I changing?* Levels: the selected items only,
a league, a discipline, the whole tournament. A change writes ``ReminderRule`` rows
(``core.notifications.reminders``): one per selected item (``item_key``) at the items level, one per category
of the selection at the others. A reminder can only be a "before" in minutes here ("at" times
stay on the reminder settings), or an "at" row: one fixed time ("a reminder at Sat 07:30").
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass

from core.notifications import items as item_providers
from core.notifications import reminders
from core.notifications.models import ReminderRule

REPLACE, ADD, REMOVE = "replace", "add", "remove"
VERBS = (REPLACE, ADD, REMOVE)

#: calendar key kind -> the item's ``rule_key`` prefix
RULE_PREFIX = {"match": "soccer.match", "event": "event", "run": "rescue.run"}


class PanelError(ValueError):
    pass


@dataclass
class Sel:
    """One selected calendar item as the reminder rules see it."""

    key: str  # calendar key, "match:12"
    rule_key: str  # "soccer.match:12"
    category: str
    discipline: str
    league_id: int | None
    name: str

    @property
    def target(self) -> reminders.Target:
        return reminders.Target(self.category, self.discipline, self.league_id, None, self.rule_key)


def scope_target(event) -> tuple[str, int | None]:
    """``(discipline, league id)`` of an event whose scope names exactly one league or one
    discipline; ``("", None)`` when it names several or none (P-N4: so league and discipline
    rules reach events)."""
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
    from core.models import TeamEvent
    from soccer.models import Match

    wanted: dict[str, list[int]] = {"match": [], "event": [], "run": []}
    for raw in keys:
        kind, _, ident = str(raw).partition(":")
        if kind in wanted and ident.isdigit():
            wanted[kind].append(int(ident))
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
                f"Rescue run {run.pk}"
                + (" (draft)" if run.stage.status == Stage.Status.DRAFT else ""),
            )
        )
    order = {k: i for i, k in enumerate(keys)}
    return sorted(out, key=lambda s: order.get(s.key, 0))


# -- the effective reminders in words -------------------------------------------------------


def _words(minutes: list[int], at=(), tz=None) -> str:
    parts = []
    if minutes:
        parts.append(", ".join(reminders.describe(m) for m in minutes) + " before")
    parts += [_at_words(a, tz) for a in at]
    return " and ".join(parts) if parts else "none"


def _at_words(moment, tz=None) -> str:
    if tz is not None:
        moment = moment.astimezone(tz)
    return f"a reminder at {moment:%a %H:%M}"


def _tz(tournament):
    return zoneinfo.ZoneInfo(tournament.timezone)


def local_iso(moment, tz) -> str:
    """A fixed time as the datetime-local value the rows edit (``2026-11-07T07:30``)."""
    return moment.astimezone(tz).strftime("%Y-%m-%dT%H:%M")


def _level_name(level: dict, names: dict) -> str:
    kind = level["type"]
    if kind == "team":
        return names["teams"].get(level["team"], "this team")
    if kind == "league":
        return names["leagues"].get(level["league"], "this league")
    if kind == "discipline":
        return names["disciplines"].get(level["discipline"], level["discipline"].title())
    return "the tournament"


def _source(effective) -> str:
    if effective.rule is None:
        return "no rule"
    return {
        "item": "its own reminders",
        "team": "the team",
        "league": "the league",
        "discipline": "the discipline",
        "tournament": "the tournament",
    }[effective.level]


def level_target(level: dict, category: str, names: dict) -> reminders.Target:
    """The representative target that a rule at ``level`` for ``category`` would match."""
    kind = level["type"]
    discipline = ""
    league_id = None
    if kind == "team":
        league_id = names["team_leagues"].get(level["team"])
        discipline = names["league_types"].get(league_id, "")
        return reminders.Target(category, discipline, league_id, level["team"], "")
    if kind == "league":
        league_id = level["league"]
        discipline = names["league_types"].get(league_id, "")
    elif kind == "discipline":
        discipline = level["discipline"]
    return reminders.Target(category, discipline, league_id, None, "")


def _names(tournament) -> dict:
    leagues = list(tournament.leagues.all())
    from core.models import Team, TeamEvent

    return {
        "leagues": {lg.pk: lg.name for lg in leagues},
        "league_types": {lg.pk: lg.league_type for lg in leagues},
        "teams": dict(Team.objects.filter(league__tournament=tournament).values_list("pk", "name")),
        "team_leagues": dict(
            Team.objects.filter(league__tournament=tournament).values_list("pk", "league_id")
        ),
        "disciplines": {d.value: d.label for d in TeamEvent.Discipline},
    }


def category_labels(tournament) -> dict[str, str]:
    from core.team_events.categories import label_map

    return label_map(tournament)


def _counted_items(tournament) -> dict:
    """What a level counts for the "(N)" in the panel: per rule key, one item and every team it
    concerns (a match is one rule key, and it counts for both of its teams).

    Notifications only concern published matches, but a reminder rule is set up before the
    schedule is published: placed matches that are not published yet count too, so a league
    with 72 placed matches does not read "(0)". A match with no team yet counts for nobody, as
    after Publish. The runs of Rescue stages that are still drafts count too, marked
    ``extra["draft"]`` (``_counts``); their teams get no reminder until the stage opens
    (``core.notifications.items.rescue_run_items``)."""
    from core.models import Stage
    from core.visibility import Visibility
    from rescue.models import RescueRun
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
    draft_runs = RescueRun.objects.filter(
        stage__league__tournament=tournament,
        team__isnull=False,
        stage__status=Stage.Status.DRAFT,
    ).select_related("stage")
    for run in draft_runs:
        rule_key = f"{RULE_PREFIX['run']}:{run.pk}"
        counted.setdefault(
            rule_key,
            item_providers.Item(
                key=rule_key,
                scope=("team", run.team_id),
                title="",
                start=run.start_time,
                fp={},
                extra={"draft": True},
                category=reminders.MATCH,
                discipline="rescue",
                league_id=run.stage.league_id,
                team_id=run.team_id,
                rule_key=rule_key,
            ),
        )
        teams.setdefault(rule_key, set()).add(run.team_id)
    return {key: (it, teams[key] - {None}) for key, it in counted.items()}


def _counts(all_items, categories, level) -> tuple[int, int]:
    """``(items, of them in draft Rescue stages)`` that ``level`` covers in ``categories``."""
    count = drafts = 0
    for it, teams in all_items.values():
        if it.category in categories and _covers(level, it, teams):
            count += 1
            drafts += bool(it.extra.get("draft"))
    return count, drafts


def _count_words(count: int, drafts: int) -> str:
    """``(5)``, or ``(5, 2 in draft stages)`` when some of them are runs of draft Rescue stages."""
    if not drafts:
        return f"({count})"
    return f"({count}, {drafts} in {'a draft stage' if drafts == 1 else 'draft stages'})"


def panel(tournament, keys, *, published_only=False) -> dict:
    """What GET returns: the selection by category and the levels it touches, each with what is
    in effect now and how many items it covers."""
    sel = selection(tournament, keys, published_only=published_only)
    names = _names(tournament)
    labels = category_labels(tournament)
    rules = reminders.load_rules(tournament)
    all_items = _counted_items(tournament)
    categories = sorted(
        {s.category for s in sel}, key=lambda c: list(labels).index(c) if c in labels else 99
    )
    by_cat = [
        {
            "category": c,
            "label": labels.get(c, c),
            "count": sum(1 for s in sel if s.category == c),
            "items": [{"key": s.key, "name": s.name} for s in sel if s.category == c][:12],
        }
        for c in categories
    ]
    levels = [{"id": "items", "type": "items", "label": f"Selected items ({len(sel)}): only these"}]
    levels[0]["now"] = _now_for_items(rules, sel, labels, _tz(tournament))
    levels[0]["rows"] = reminders.effective_with_source(rules, sel[0].target).befores if sel else []
    levels[0]["at"] = (
        [
            local_iso(m, _tz(tournament))
            for m in reminders.effective_with_source(rules, sel[0].target).fixed_times
        ]
        if sel
        else []
    )
    leagues = sorted({s.league_id for s in sel if s.league_id is not None})
    disciplines = sorted({s.discipline for s in sel if s.discipline})
    for lid in leagues:
        level = {"type": "league", "league": lid}
        levels.append(
            _level_row(
                f"league:{lid}", level, categories, rules, names, labels, all_items, _tz(tournament)
            )
        )
    for d in disciplines:
        level = {"type": "discipline", "discipline": d}
        levels.append(
            _level_row(
                f"discipline:{d}",
                level,
                categories,
                rules,
                names,
                labels,
                all_items,
                _tz(tournament),
            )
        )
    levels.append(
        _level_row(
            "tournament",
            {"type": "tournament"},
            categories,
            rules,
            names,
            labels,
            all_items,
            _tz(tournament),
        )
    )
    return {"selected": len(sel), "categories": by_cat, "levels": levels, "cannot": []}


def _now_for_items(rules, sel, labels, tz=None) -> str:
    seen = {}
    for s in sel:
        eff = reminders.effective_with_source(rules, s.target)
        seen.setdefault(s.category, (eff.befores, eff.fixed_times, _source(eff)))
    return " · ".join(
        f"{labels.get(c, c)}: {_words(b, a, tz)} (from {src})" for c, (b, a, src) in seen.items()
    )


def _level_row(ident, level, categories, rules, names, labels, all_items, tz=None) -> dict:
    where = _level_name(level, names)
    parts, rows, at = [], None, None
    for c in categories:
        target = level_target(level, c, names)
        eff = reminders.effective_with_source(rules, target)
        rows = eff.befores if rows is None else rows
        at = eff.fixed_times if at is None else at
        parts.append(
            f"{labels.get(c, c)}: {_words(eff.befores, eff.fixed_times, tz)} (from {_source(eff)})"
        )
    count, drafts = _counts(all_items, set(categories), level)
    cats = " and ".join(f"every {labels.get(c, c)}" for c in categories)
    return {
        "id": ident,
        **level,
        "label": f"{where.capitalize() if level['type'] == 'tournament' else where}: {cats} "
        + _count_words(count, drafts),
        "count": count,
        "draft": drafts,
        "now": " · ".join(parts),
        "rows": rows or [],
        "at": [local_iso(m, tz) for m in at or ()] if tz else [],
    }


def _covers(level, item, teams) -> bool:
    kind = level["type"]
    if kind == "team":
        return level["team"] in teams
    if kind == "league":
        return item.league_id == level["league"]
    if kind == "discipline":
        return item.discipline == level["discipline"]
    return True


# -- the diff in words ----------------------------------------------------------------------


def describe_change(
    tournament, level: dict, sel: list[Sel], verb: str, minutes: list[int], at=()
) -> list[str]:
    """Bullets for what a change would do, from the effective reminders before and after."""
    tz = _tz(tournament)
    names = _names(tournament)
    labels = category_labels(tournament)
    rules = step_rules(tournament) if level["type"] != "items" else reminders.load_rules(tournament)
    n = len(sel)
    lines = []
    if level["type"] == "items":
        if verb == REMOVE:
            return [
                f"remove every reminder of the {n} selected item{'s' if n != 1 else ''}; they fall "
                "back to nothing, not to the default"
            ]
        now = {tuple(reminders.effective_with_source(rules, s.target).befores) for s in sel}
        floors = sorted(
            set().union(*(set(reminders.minimum_above(rules, s.target)) for s in sel)),
            reverse=True,
        )
        if verb == REPLACE:
            lines.append(
                f"replace the reminders of the {n} selected item{'s' if n != 1 else ''} with {_words(minutes, at, tz)}"
            )
            if set(minutes) == set(next(iter(now))) and len(now) == 1:
                lines[-1] += " (no change yet)"
        else:
            lines += [
                f"add a reminder {reminders.describe(m)} before for the {n} selected item{'s' if n != 1 else ''} only"
                for m in minutes
            ]
            lines += [
                f"add {_at_words(a, tz)} for the {n} selected item{'s' if n != 1 else ''} only"
                for a in at
            ]
            if len(now) == 1 and now != {()}:
                lines.append(f"keep {_words(list(next(iter(now))))}")
        if floors:
            lines.append(
                f"the {', '.join(reminders.describe(m) for m in floors)} floor from a level above stays"
            )
        return lines
    where = _level_name(level, names)
    categories = sorted({s.category for s in sel})
    every = " and ".join(f"every {labels.get(c, c)}" for c in categories)
    scope = "" if level["type"] == "tournament" else f" of {where}"
    if verb == REMOVE:
        lines.append(f"remove every reminder for {every}{scope}; they fall back to nothing")
    elif verb == REPLACE:
        lines.append(f"set {_words(minutes, at, tz)} for {every}{scope}")
        for c in categories:
            before = reminders.effective_with_source(rules, level_target(level, c, names)).befores
            for m in sorted(set(before) - set(minutes), reverse=True):
                lines.append(
                    f"disable the {reminders.describe(m)} reminder for {labels.get(c, c)}{scope}"
                )
    else:
        lines += [
            f"add a reminder {reminders.describe(m)} before for {every}{scope}" for m in minutes
        ]
        lines += [f"add {_at_words(a, tz)} for {every}{scope}" for a in at]
    own = _lower_rules(rules, level, names)
    if own:
        lines.append(
            f"{len(own)} item{'s' if len(own) != 1 else ''} or teams with their own reminders keep them"
        )
    return lines


def _lower_rules(rules, level, names):
    """Rules more specific than ``level`` that sit under it (a team's, an item's)."""
    out = []
    for r in rules:
        lvl = reminders.level(r)
        if level["type"] == "team":
            if lvl == "item" and r.team_id in (None, level["team"]):
                out.append(r)
            continue
        if lvl not in ("team", "item"):
            continue
        if (
            level["type"] == "league"
            and r.league_id not in (None, level["league"])
            and lvl == "team"
        ):
            continue
        out.append(r)
    return out


# -- the write ------------------------------------------------------------------------------


def parse_minutes(rows) -> list[int]:
    """The "before" rows: minutes (ints) or ``{"before": minutes}``; ``{"at": ...}`` rows are
    ``parse_at``'s. A bad one raises ``PanelError``."""
    out = []
    for row in rows or []:
        if isinstance(row, dict) and "at" in row:
            continue
        value = row.get("before") if isinstance(row, dict) else row
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise PanelError("A reminder is a whole number of minutes before the start.")
        if value > reminders.MAX_MINUTES:
            raise PanelError("A reminder can reach at most 14 days back.")
        out.append(value)
    out = sorted(set(out), reverse=True)
    if len(out) > reminders.MAX_REMINDERS_PER_RULE:
        raise PanelError(f"At most {reminders.MAX_REMINDERS_PER_RULE} reminders per rule.")
    return out


def parse_at(rows, tz) -> list[datetime.datetime]:
    """The "at" rows: ``{"at": "2026-11-07T07:30"}`` in the tournament's time (or with an
    offset). Blank rows are ignored; a bad one raises ``PanelError``."""
    out = set()
    for row in rows or []:
        if not (isinstance(row, dict) and "at" in row):
            continue
        raw = str(row["at"] or "").strip()
        if not raw:
            continue
        try:
            moment = datetime.datetime.fromisoformat(raw)
        except ValueError as exc:
            raise PanelError(
                "A fixed reminder is a date and a time, like 2026-11-07T07:30."
            ) from exc
        out.add(moment if moment.tzinfo else moment.replace(tzinfo=tz))
    found = sorted(out)
    if len(found) > reminders.MAX_REMINDERS_PER_RULE:
        raise PanelError(f"At most {reminders.MAX_REMINDERS_PER_RULE} reminders per rule.")
    return found


def apply(
    tournament, level: dict, sel: list[Sel], verb: str, minutes: list[int], user=None, at=()
) -> int:
    """Write the rules; returns how many rows were written. ``replace`` and ``add`` need at least
    one row."""
    if verb not in VERBS:
        raise PanelError("Choose Replace, Add or Remove.")
    if not sel:
        raise PanelError("Select something first.")
    if verb != REMOVE and not (minutes or at):
        raise PanelError("Add at least one reminder, or use Remove all.")
    rules = reminders.load_rules(tournament)
    names = _names(tournament)
    written = 0
    if level["type"] == "items":
        for key in dict.fromkeys(s.rule_key for s in sel):
            item = next(s for s in sel if s.rule_key == key)
            eff = reminders.effective_with_source(rules, item.target)
            new = _apply_verb(eff.befores, verb, minutes)
            new_at = _apply_at(eff.fixed_times, verb, at)
            _write(tournament, {"item_key": key}, new, user, new_at, clear_minimum=verb == REMOVE)
            written += 1
        return written
    for category in sorted({s.category for s in sel}):
        target = level_target(level, category, names)
        selectors = {"category": category}
        if level["type"] == "team":
            selectors["team_id"] = level["team"]  # a team rule sets no league (core.views.team)
        elif level["type"] == "league":
            selectors["league_id"] = level["league"]
        elif level["type"] == "discipline":
            selectors["discipline"] = level["discipline"]
        existing = _own_rule(rules, selectors)
        if existing is not None:
            base, base_at = _before_list(existing), reminders._at(existing.reminders)
        else:
            eff = reminders.effective_with_source(rules, target)
            base, base_at = eff.befores, eff.fixed_times
        _write(
            tournament,
            selectors,
            _apply_verb(base, verb, minutes),
            user,
            _apply_at(base_at, verb, at),
            clear_minimum=verb == REMOVE,
        )
        written += 1
    return written


def _apply_at(base, verb, at) -> list:
    if verb == REMOVE:
        return []
    if verb == REPLACE:
        return list(at)
    return sorted(set(base) | set(at))


def _before_list(rule) -> list[int]:
    return sorted({e["before"] for e in rule.reminders if "before" in e}, reverse=True)


def _own_rule(rules, selectors):
    for r in rules:
        if (
            r.category == selectors.get("category", "")
            and (r.league_id or None) == selectors.get("league_id")
            and r.discipline == selectors.get("discipline", "")
            and r.team_id == selectors.get("team_id")
            and not r.item_key
        ):
            return r
    return None


def _apply_verb(base, verb, minutes) -> list[int]:
    if verb == REMOVE:
        return []
    if verb == REPLACE:
        return list(minutes)
    return sorted(set(base) | set(minutes), reverse=True)


def _write(
    tournament, selectors: dict, minutes: list[int], user, at=(), *, clear_minimum=False
) -> None:
    lookup = {
        "tournament": tournament,
        "category": selectors.get("category", ""),
        "discipline": selectors.get("discipline", ""),
        "league_id": selectors.get("league_id"),
        "team_id": selectors.get("team_id"),
        "item_key": selectors.get("item_key", ""),
    }
    rule = ReminderRule.objects.filter(**lookup).first()
    entries = reminders.as_entries(minutes, list(at))
    if rule is None:
        ReminderRule.objects.create(**lookup, reminders=entries, set_by=user)
    else:
        rule.reminders = entries
        if clear_minimum:
            rule.minimum = []
        rule.set_by = user
        rule.save()


# -- the setup step: one category and one level at a time ------------------------------------


def category_sel(category: str) -> list[Sel]:
    """The "selection" of the Reminders step: no items, only a category (``apply`` and
    ``describe_change`` read the categories of the selection at every level but ``items``)."""
    return [Sel(key="", rule_key="", category=category, discipline="", league_id=None, name="")]


def level_of_value(tournament, value: str) -> dict:
    """The level a value of the ``mode="where"`` tree stands for: ``everyone`` (the tournament),
    ``d:<discipline>``, ``l:teams:<league>`` or ``t:<team>``."""
    from core.models import TeamEvent

    value = str(value or "")
    if value in ("", "everyone"):
        return {"type": "tournament"}
    kind, _, rest = value.partition(":")
    if kind == "d" and rest in TeamEvent.Discipline.values:
        return {"type": "discipline", "discipline": rest}
    if (
        kind == "l"
        and rest.startswith("teams:")
        and rest[6:].isdigit()
        and tournament.leagues.filter(pk=int(rest[6:])).exists()
    ):
        return {"type": "league", "league": int(rest[6:])}
    if kind == "t" and rest.isdigit():
        from core.models import Team

        if Team.objects.filter(pk=int(rest), league__tournament=tournament).exists():
            return {"type": "team", "team": int(rest)}
    raise PanelError(
        "Choose one place in the tree: the tournament, Soccer, Rescue or OnStage, a league or a team."
    )


def step_rules(tournament) -> list:
    """The rules the step reads: the saved ones, or the suggested ones (unsaved rows of
    ``reminders.SEED``) while the tournament has no tournament-level rule yet."""
    rules = reminders.load_rules(tournament)
    if any(reminders.level(r) == "tournament" for r in rules):
        return rules
    suggested = [
        ReminderRule(
            tournament=tournament,
            category=category,
            reminders=reminders.as_entries(list(befores)),
            minimum=reminders.as_entries(list(floor)),
        )
        for category, (befores, floor) in reminders.SEED.items()
    ]
    return [*rules, *suggested]


def step_panel(tournament, level: dict, category: str) -> dict:
    """What the step shows for ``category`` at ``level``: the live line, what is in effect now
    and from where, and the rows to start the editor from."""
    tz = _tz(tournament)
    names = _names(tournament)
    labels = category_labels(tournament)
    if category not in labels:
        raise PanelError("Choose an calendar item category.")
    rules = step_rules(tournament)
    eff = reminders.effective_with_source(rules, level_target(level, category, names))
    all_items = _counted_items(tournament)
    count, drafts = _counts(all_items, {category}, level)
    where = _level_name(level, names)
    scope = "" if level["type"] == "tournament" else f" of {where}"
    return {
        "level": level,
        "category": category,
        "label": labels[category],
        "count": count,
        "draft": drafts,
        "line": f"every {labels[category]}{scope} {_count_words(count, drafts)}",
        "now": f"{_words(eff.befores, eff.fixed_times, tz)} (from {_source(eff)})",
        "rows": eff.befores,
        "at": [local_iso(m, tz) for m in eff.fixed_times],
    }
