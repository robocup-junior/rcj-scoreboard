"""The context of the calendar component: the page (``calendar/app.html``) and the stage
fixtures page embed the same ``calendar/_component.html`` with it.

The embed passes its ``stage``: the browser then shows matches of other stages and leagues
*faded* (state ``grey``, as a chip greys them; ``matchState`` in ``static/js/calendar_core.js``),
and moving one asks first (F4b).
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from django.http import QueryDict
from django.template.loader import render_to_string
from django.utils.formats import date_format
from django.utils.translation import gettext, pgettext
from django.utils.translation import gettext_lazy as _

from core.calendar.feed import importance_choices, minutes
from core.calendar.filters import (
    HIDE,
    PUB_LABELS,
    REVIEW_PUB,
    SHOW,
    event_state,
    field_state,
    match_state,
    parse,
)
from core.calendar.page import build_calendar_data, default_day, list_days
from core.ids import parse_pk
from core.models import tournament_tz
from core.numbering import natural_name_key
from core.web.widgets import PickGroup, league_group

#: The Field types pick list's groups (``fieldTypes`` in the calendar data).
FIELD_TYPE_GROUPS = (("soccer", _("Soccer fields")), ("rescue", _("Rescue fields")))


def without_review(return_to: str) -> str:
    """``return_to`` as the address bar shows it once Review has run: ``?review=1&focus=…`` select
    and jump once, so a return from an item form keeps the published chips but does not review
    again."""
    path, _, query = return_to.partition("?")
    get = QueryDict(query, mutable=True)
    if "review" not in get and "focus" not in get:
        return return_to
    if get.get("review") and not get.get("pub"):
        get["pub"] = ",".join(REVIEW_PUB)
    get.pop("review", None)
    get.pop("focus", None)
    return f"{path}?{get.urlencode(safe=',')}" if get else path


def round_groups(data: dict) -> list:
    """The Rounds pick list of the tray (Matches without a time): per league, the rounds of the
    matches and runs the caller may move. Placed ones count too: dropped on the tray, they wait
    there."""
    rounds: dict[int, dict[str, str]] = {}
    for item in [*data["matches"], *data["unplaced"]]:
        if item.get("edit") and item.get("groupKey"):
            rounds.setdefault(item["league"], {})[item["groupKey"]] = item["group"]
    return [
        (
            league_group(SimpleNamespace(pk=lg["id"], name=lg["name"], abbrev=lg["abbrev"])),
            sorted(rounds[lg["id"]].items(), key=lambda kv: natural_name_key(kv[1])),
        )
        for lg in data["leagues"]
        if lg["id"] in rounds
    ]


def list_html(context, request=None) -> str:
    """Render the same list rows for the initial page and a data refresh.

    ``request`` only gives the page to return to: the template takes no context processors."""
    if request is not None:
        from core.web.nav import safe_next_url

        context = {**context, "return_to": safe_next_url(request) or context.get("return_to", "")}
    return render_to_string("calendar/_app_list.html", context)


@dataclass(frozen=True)
class Slice:
    """How much of the calendar an embed shows (SLICE-7 a). The Calendar page uses the default
    and is unchanged. An embed passes what it needs: ``tables`` (table ids; ``None`` = all),
    ``events_lane`` (the Events lane at the left), ``paint`` (Hours mode on from the start) and
    ``toggle`` (the "Full calendar" switch at the top right; every embed has it)."""

    tables: tuple[int, ...] | None = None
    events_lane: bool = True
    paint: bool = False
    toggle: bool = False

    @property
    def tables_csv(self) -> str:
        return ",".join(str(t) for t in self.tables) if self.tables is not None else ""


def scope_badge(scope, leagues, teams) -> str:
    """The short scope text of an event row (ALL, SOCCER, IR+IR2, TEAM name, GROUP 3...)."""
    if not scope:
        return ""
    parts = [d.upper() for d in scope["disciplines"]]
    parts += [leagues[i]["abbrev"] for i in scope["leagues"] if i in leagues]
    if len(scope["teams"]) == 1:
        name = teams.get(scope["teams"][0], {}).get("name", "")
        parts.append(gettext("TEAM %(name)s") % {"name": name})
    elif scope["teams"]:
        parts.append(gettext("GROUP %(n)s") % {"n": len(scope["teams"])})
    return "+".join(parts) if parts else gettext("ALL")


def first_day_of_stage(data: dict, stage_id: int) -> str:
    """The date of the stage's earliest placed match, else ``"tour"`` (all days)."""
    days = sorted(m["day"] for m in data["matches"] if m.get("stage") == stage_id and m["day"])
    return days[0] if days else "tour"


def app_page_context(
    tournament,
    staff,
    get,
    return_to,
    *,
    stage=None,
    data=None,
    list_data=None,
    compact=False,
    slice=None,
) -> dict:
    """The template context of the calendar component.

    ``stage`` (a ``core.models.Stage``) makes it an embed: no chips, other stages' matches
    faded, no state in the URL, and the first day shown is the stage's own. ``compact`` draws the
    smaller grid without being an embed of a stage (the wizard's Breaks step). ``list_data``
    feeds the list view when the grid shows copies of the items (Show by People or Team).
    """
    data = data if data is not None else build_calendar_data(tournament, staff)
    list_data = list_data if list_data is not None else data
    if slice is None:
        slice = Slice(toggle=True) if stage is not None else Slice()
    leagues = {lg["id"]: lg for lg in data["leagues"]}
    teams = {t["id"]: t for t in data["teams"]}
    state = parse(get)
    state.field_types &= {ft["code"] for ft in data["fieldTypes"]}
    if stage is None:
        # Old links: ``?league=<pk>`` meant "only this league".
        only = parse_pk(get.get("league"))
        if only in leagues:
            for lid in leagues:
                if lid != only:
                    state.chips.setdefault(f"l:{lid}", "hide")
    else:
        state.chips.clear()
        state.teams.clear()
        state.field_types.clear()
        state.hide_others = False
        state.pub.clear()
    state.teams &= set(teams)
    days = [d["date"] for d in data["days"]]
    if stage is not None:
        day = get.get("day") or first_day_of_stage(data, stage.pk)
    else:
        default = default_day(tournament, [d["date"] for d in data["days"] if not d.get("outside")])
        day = get.get("day") or get.get("date") or default
        if get.get("view") == "week":
            day = "tour"
    if day not in days:
        day = "tour"
    view = "list" if get.get("view") == "list" else "calendar"
    level = "blocks" if get.get("detail") == "blocks" else "every"
    rows = list_days(list_data)
    location_types = list_data["locationTypes"]
    for day_rows in rows:
        for row in day_rows["rows"]:
            if row["kind"] == "event":
                row["state"] = event_state(state, row["data"], leagues, teams)
            else:
                row["state"] = match_state(state, row["data"], leagues)
            if field_state(state, row["data"], location_types) == HIDE:
                row["state"] = HIDE
            row["selected_scope"] = scope_badge(row.get("data", {}).get("scope"), leagues, teams)
        day_rows["shown"] = sum(1 for r in day_rows["rows"] if r["state"] != "hide")
    from core.notifications import reminders

    # The Leagues pick list: the leagues shown, the others greyed or hidden ("hide the others").
    # A query from the old chips (``hide=d:rescue``) reads the same way: a league's state is the
    # worse of its discipline's and its own.
    league_state = {
        lg["id"]: max(
            state.chip(f"d:{lg['discipline']}"),
            state.chip(f"l:{lg['id']}"),
            key=("show", "grey", "hide").index,
        )
        for lg in data["leagues"]
    }
    league_filtered = any(s != SHOW for s in league_state.values())

    return {
        "data": data,
        # Publishing a cancelled event remains possible even though it cannot be dragged.
        "can_publish": any(m["edit"] for m in [*list_data["matches"], *list_data["unplaced"]])
        or any(e.get("publishable", False) for e in list_data["events"]),
        "rows": rows,
        "rem_units": [name for name, _ in reminders.UNITS],
        "filters": state,
        "view": view,
        "level": level,
        "day": day,
        "embed_stage": stage.pk if stage is not None else None,
        "compact": compact or stage is not None,
        "slice": slice,
        "page_state": {"view": view, "level": level, "day": day, **state.as_dict()},
        "by": data.get("by", "location"),
        "by_choices": [
            ("location", gettext("Location")),
            ("people", gettext("People")),
            ("team", gettext("Team")),
        ],
        # The match panel's Important pick list (calendar/_match_panel.html).
        "importance_choices": importance_choices(),
        "league_groups": [
            (
                PickGroup(d["label"]),
                [
                    (lg["id"], f"{lg['name']} ({lg['abbrev']})")
                    for lg in data["leagues"]
                    if lg["discipline"] == d["key"]
                ],
            )
            for d in data["disciplines"]
        ],
        "league_picked": [i for i, s in league_state.items() if s == SHOW]
        if league_filtered
        else [],
        "league_hide_others": any(s == HIDE for s in league_state.values()),
        "league_attrs": {"data-league": ""},
        "field_type_groups": [
            (
                PickGroup(label),
                [(ft["code"], ft["name"]) for ft in data["fieldTypes"] if ft["group"] == group],
            )
            for group, label in FIELD_TYPE_GROUPS
        ],
        "field_type_picked": sorted(state.field_types),
        "field_type_attrs": {"data-field-type": ""},
        "team_groups": [
            (
                league_group(SimpleNamespace(pk=lg["id"], name=lg["name"], abbrev=lg["abbrev"])),
                [
                    (t["id"], t["name"])
                    for t in sorted(data["teams"], key=lambda t: t["name"].casefold())
                    if t["league"] == lg["id"]
                ],
            )
            for lg in data["leagues"]
        ],
        "team_picked": sorted(state.teams),
        "team_attrs": {"data-team": ""},
        # The tray's own Rounds pick list (the Leagues and Teams lists above apply to it too).
        "round_groups": round_groups(list_data),
        # The published chips beside the Leagues and Teams filters: (key, label, switched on).
        "pub_chips": [(key, gettext(label), key in state.pub) for key, label in PUB_LABELS.items()],
        "return_to": without_review(return_to),
        "total_rows": sum(len(d["rows"]) for d in rows),
    }


# --- the small calendar (``calendar/_mini.html``, ``static/js/mini_calendar.js``) -----------

#: Minutes shown before and after the item, and the most columns (the item's own locations plus
#: neighbours of the same group). ``static/js/mini_calendar.js`` applies the same rule live.
MINI_MARGIN = 90
MINI_COLUMNS = 4


def mini_window(tables, day: str, start: int, end: int, held) -> dict:
    """What the small calendar shows around an item from ``start`` to ``end`` (minutes) on
    ``day``: MINI_MARGIN before and after (to the quarter hour), the columns of the locations
    it holds (``held``) plus their nearest neighbours of the same group up to MINI_COLUMNS, or
    the Calendar items lane (``lane``) when it holds none."""
    order = [t["id"] for t in tables]
    group = {t["id"]: t["group"] for t in tables}
    held = set(held)
    own = [i for i in order if i in held]
    cols = list(own)
    if own:
        same = [i for i in order if group[i] == group[own[0]]]
        at = same.index(own[0])
        near = sorted(
            (i for i in same if i not in own),
            key=lambda i: (abs(same.index(i) - at), same.index(i) < at),
        )
        cols = sorted(own + near[: max(0, MINI_COLUMNS - len(own))], key=order.index)
    return {
        "day": day,
        "from": max(0, (start - MINI_MARGIN) // 15 * 15),
        "to": min(1440, -(-(end + MINI_MARGIN) // 15) * 15),
        "tables": cols,
        "lane": not own,
    }


def mini_context(
    tournament,
    staff,
    *,
    day=None,
    start=None,
    end=None,
    held=(),
    hide="",
    days=(),
    only=None,
    without=frozenset(),
) -> dict:
    """The context of ``calendar/_mini.html``: the day's cut of the calendar data and the window
    around the item (``mini_window``). Without a ``day`` (nothing placed yet) it opens on the
    tournament's first day at its first hours. ``hide``: the key of the item the page draws
    itself as the movable one (``event:12``, ``match:7``). ``days``: several days side by side
    (``day`` is the first), cut in one go so the window needs no refresh. ``only``: location ids;
    the other location columns are left out (the Calendar items lane stays). ``without``: pks of
    calendar items to show as already replaced (``FeedContext.without``)."""
    from core.calendar.page import window_only

    full = build_calendar_data(tournament, staff, without=without)
    all_days = [d["date"] for d in full["days"]]
    day = day or (all_days[0] if all_days else tournament.start_date.isoformat())
    if start is None or end is None:
        start, end = full["from"] + MINI_MARGIN, full["from"] + MINI_MARGIN + 60
    data = window_only(full, ",".join(days) if days else day)
    if only is not None:
        data["tables"] = [t for t in data["tables"] if t["id"] in only]
    window = mini_window(data["tables"], day, start, end, held)
    if days:
        window["days"] = list(days)
    return {
        "mini": {
            "data": data,
            "state": {
                "view": "calendar",
                "level": "every",
                "day": day,
                "chips": {},
                "teams": [],
                "hideOthers": False,
                "window": window,
            },
            "hide": hide,
        }
    }


def plan_item(tournament, start, end, location, label, level, reasons) -> dict:
    """The keys of one proposed item that ``static/js/plan_preview.js`` reads, in local time: the
    location (``table``), ``start`` and ``end`` (``YYYY-MM-DDTHH:MM``), the card's ``label``, the
    check's ``level`` and ``reasons`` and the time and place in words (``when``, ``where``). A
    planner (interview slots, rescue runs) spreads its own keys beside them."""
    tz = tournament_tz(tournament)
    start, end = start.astimezone(tz), end.astimezone(tz)
    return {
        "table": location.pk,
        "start": f"{start:%Y-%m-%dT%H:%M}",
        "end": f"{end:%Y-%m-%dT%H:%M}",
        "label": label,
        "level": level,
        "reasons": reasons,
        "when": f"{date_format(start, pgettext('date format', 'D j M H:i'))}-{end:%H:%M %Z}",
        "where": location.name,
    }


def plan_calendar(tournament, staff, spans, *, only=None, without=frozenset()) -> dict:
    """The small calendar over every day of a plan, as ``plan_preview.js`` draws it: ``spans`` are
    ``(start, end, location)`` of the proposed items (aware). It opens on the first one's day and
    hours, with its location held; ``only``: location ids to keep as columns, ``without``: the
    calendar items the plan replaces (``mini_context``). Empty when nothing is proposed."""
    if not spans:
        return {}
    tz = tournament_tz(tournament)
    start, end, location = min(spans, key=lambda span: span[0])
    start, end = start.astimezone(tz), end.astimezone(tz)
    return mini_context(
        tournament,
        staff,
        day=start.date().isoformat(),
        days=sorted({span[0].astimezone(tz).date().isoformat() for span in spans}),
        start=minutes(start),
        end=minutes(end),
        held=[location.pk],
        only=only,
        without=without,
    )
