"""The dashboard's to-do card: every league's to-dos in one list, and its filter."""

from __future__ import annotations

from core.models import League
from core.people import todo as volunteer_todo
from core.setup.todo import (
    State,
    TodoContext,
    TodoPanel,
    build_panel,
    split_by_state,
    tournament_todo,
    visible_items,
)
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.widgets import league_label

#: The League filter's row for the to-dos of the whole tournament.
NO_LEAGUE = "none"


def dashboard_todo(request, tournament, staff) -> tuple[TodoPanel | None, dict]:
    """Every league's to-dos in one list (what is left, what is done and what was dismissed),
    each row tagged with the leagues it counts for; and its filter, saved per user.

    The League filter offers the leagues whose to-dos the viewer sees or which they hold a
    capability in (OnStage has no to-dos of its own), and "No league" for the to-dos of the
    whole tournament; ticking none means every league. A row of the whole tournament shows
    while the "Show tournament-wide to-dos" switch is on ("No league" turns it on); a row of
    leagues while no league is ticked or one of its leagues is. "All volunteer to-dos"
    (``?todo=volunteers``) shows every volunteer to-do, whatever the League filter and the
    switch say.

    The panel is ``None`` when every item is done and no filter is on.
    """
    ctx = TodoContext.load(tournament, staff=staff, user=request.user)
    grouped = tournament_todo(ctx)
    items = [item for league_items in grouped.values() for item in league_items]
    visible = visible_items(items, staff)
    tagged = {pk for item in visible for pk in item.league_ids}
    offered = [
        league
        for league in ctx.leagues
        if league.league_type != League.Type.ONSTAGE and (league.pk in tagged or staff.caps(league))
    ]
    spec = _filter_spec(offered)
    state = resolve_filters(request, tournament, spec)
    ticked = set(state.values.get("league", []))
    if NO_LEAGUE in ticked:  # "No league" shows the tournament's to-dos: the switch is on
        state.values.pop("wide", None)
        state.raw.pop("wide", None)
    wide_on = "wide" not in state.values
    only = state.values.get("todo", "")
    panel = build_panel(
        _narrowed(items, ticked, wide_on=wide_on, only=only),
        staff=staff,
        now=ctx.now,
        started=ctx.now >= ctx.event_start,
        read_only=tournament.is_archived,
    )
    labels = dict(volunteer_todo.CATEGORIES)
    todo_filter = {
        "value": only,
        "label": labels.get(only, ""),
        "choices": [("", "All to-dos"), *volunteer_todo.CATEGORIES],
        # The Show control, while the viewer has a volunteer to-do or it is on.
        "categories": bool(only) or any(volunteer_todo.is_volunteer_item(i) for i in visible),
        "league_choices": [(NO_LEAGUE, "No league"), *league_filter_groups(offered)],
        "league_selected": state.values.get("league", []),
        "wide_on": wide_on,
        # "All volunteer to-dos" passes over the League filter and the switch: say so.
        "every_note": only == volunteer_todo.ALL and bool(ticked or not wide_on),
        # The card is open while something is needed from the viewer or a filter is on.
        "collapsed": not panel.needed_count and not state.values,
        **filter_bar_context(
            spec,
            state,
            shown=panel.open_count,
            total=len(split_by_state(visible)[State.OPEN]),
            noun="open to-do",
            league_field="",
            choices=(
                (
                    "league",
                    "League",
                    {
                        NO_LEAGUE: "No league",
                        **{str(league.pk): league_label(league) for league in offered},
                    },
                ),
                ("wide", "Whole tournament", {"off": "hidden"}),
                ("todo", "Show", labels),
            ),
        ),
    }
    gone = (panel.empty or panel.all_done) and not state.values
    return None if gone else panel, todo_filter


def _filter_spec(leagues) -> FilterSpec:
    """``?todo=`` (one of ``core.people.todo.CATEGORIES``), ``?league=`` (ids of ``leagues``, or
    :data:`NO_LEAGUE`) and ``?wide=off`` (the tournament-wide to-dos hidden)."""
    return FilterSpec(
        key="dashboard_todo",
        fields={
            "todo": lambda raw: raw if raw in dict(volunteer_todo.CATEGORIES) else None,
            "league": multi_cleaner({NO_LEAGUE, *(str(league.pk) for league in leagues)}),
            "wide": lambda raw: raw if raw == "off" else None,
        },
        multi=frozenset({"league"}),
    )


def _narrowed(items, ticked: set[str], *, wide_on: bool, only: str) -> list:
    """The items the filter leaves (the rules are in :func:`dashboard_todo`)."""
    if only:
        items = [item for item in items if volunteer_todo.in_category(item, only)]
    if only == volunteer_todo.ALL:
        return items
    pks = {int(pk) for pk in ticked - {NO_LEAGUE}}
    return [
        item
        for item in items
        if (wide_on if item.tournament_wide else not ticked or item.league_ids & pks)
    ]
