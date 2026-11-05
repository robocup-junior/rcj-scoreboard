"""The setup wizard (#310, redesigned 2026-11-04): a guide that runs inside the normal app.

The wizard is not a set of pages of its own. Each step names an ordinary app page (the tournament
edit page, the league picker, a league's settings, ...); a bar at the top of those pages carries
the progress and Back, Skip and Continue. What the wizard remembers lives on the tournament, in
``Tournament.setup_wizard``::

    {"enabled": true, "closed": false, "current": "leagues", "league": "", "steps": {"basics": "done"}}

* ``enabled``: the tournament has a wizard (set when it is created; older ones have none).
* ``closed``: the bar was closed; the dashboard banner and the sidebar badge stay until every
  step is done or skipped.
* ``current`` and ``league``: the cursor. The league-settings step walks the league pages one
  after another, so a position is a step plus, there, a league code.
* ``steps``: ``"done"`` or ``"skipped"``; a step missing here is still open.

Every step can be skipped and none blocks another. A step that makes no sense without an earlier
skipped one shows a warning naming what is missing (``blockers``), and stays usable.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.urls import reverse

DONE = "done"
SKIPPED = "skipped"


@dataclass(frozen=True)
class Step:
    key: str
    label: str  # the name in the bar and the progress pills
    lead: str  # one line under the bar's title
    #: Names of the app pages this step opens (url names without the namespace) that count as
    #: "on the step" for the bar; the first is where the step goes. ``None``: a stub page.
    pages: tuple[str, ...] = ()
    #: Steps this one makes no sense without (S25).
    needs: tuple[str, ...] = ()
    #: True: a step of part 2 of the wizard rework; it opens today's page for the job and the
    #: bar says so.
    part2: bool = False
    #: The sidebar item whose page the step is, for the pill's tooltip.
    side: str = ""

    @property
    def url_name(self) -> str | None:
        if not self.pages:
            return None
        first = self.pages[0]
        return first if ":" in first else f"tournament:{first}"


STEPS: tuple[Step, ...] = (
    Step(
        "basics",
        "Basics",
        "Name, dates and the daily time window for matches.",
        pages=("edit",),
        side="Edit",
    ),
    Step(
        "leagues",
        "Leagues",
        "Tick the leagues that take part. Each ticked league is configured next, one after another.",
        pages=("league_select",),
        side="Leagues",
    ),
    Step(
        "lset",
        "League settings",
        "Points, tiebreaks, goal-difference cap and daily hours of each ticked league, one after "
        "another. The format (Swiss rounds, finals) is set later, in the Stages step.",
        pages=("league_edit",),
        needs=("leagues",),
        side="Leagues",
    ),
    Step(
        "tables",
        "Fields and tables",
        "The playing places.",
        pages=(
            "field_list_all",
            "field_names_all",
            "field_create_all",
            "field_edit_all",
            "field_delete_all",
        ),
        side="Fields",
    ),
    Step(
        "teams",
        "Teams",
        "Optional now. Teams can arrive after setup.",
        pages=("team_list_all",),
        side="Teams",
    ),
    Step(
        "people",
        "Volunteer Accounts",
        "How people join, who approves them, and what each role may do. Adding people now is optional.",
        pages=("staff_roles", "join_settings"),
        side="Volunteer Accounts",
    ),
    Step(
        "breaks",
        "Breaks and ceremonies",
        "Lunch, ceremonies and briefings on the calendar. Tick what to add, then draw anything else.",
        pages=(
            "calendar",
            "team_event_list",
            "team_event_create",
            "team_event_edit",
            "team_event_series",
        ),
        side="Calendar",
    ),
    Step(
        "stages",
        "Stages",
        "Each league plays a series of stages.",
        pages=("stage_series", "league_list", "entry_list"),
        needs=("leagues",),
        side="Leagues",
    ),
    Step(
        "blocks",
        "Schedule blocks",
        "Reserve calendar slots for every core block of the stage series.",
        needs=("stages", "tables"),
        part2=True,
    ),
    Step(
        "inspect",
        "Inspection",
        "How each league's robots are inspected.",
        pages=(
            "setup_inspection",
            "soccer:inspection_profile",
            "soccer:inspection_items",
            "soccer:inspection_modules",
            "soccer:inspection_module_edit",
        ),
        needs=("leagues",),
        side="Leagues",
    ),
    Step(
        "handin",
        "Hand-in materials",
        "Which materials teams hand in, by when, how they are scored and who reviews them.",
        pages=(
            "materials:hub",
            "materials:config",
            "materials:review_config",
            "materials:review_assignments",
        ),
        needs=("leagues",),
        side="Materials",
    ),
    Step(
        "remind",
        "Reminders",
        "What the app reminds people of on its own, and the least a team may be sent.",
        pages=("notification_settings",),
        side="Mail",
    ),
    Step(
        "review",
        "Review",
        "What is done, what was skipped, and what still needs you. You can finish at any time.",
        pages=("setup",),
        side="Setup wizard",
    ),
)
BY_KEY = {step.key: step for step in STEPS}
KEYS = tuple(step.key for step in STEPS)
FIRST = KEYS[0]
LAST = KEYS[-1]
#: The step that walks the leagues' settings pages.
WALK = "lset"


def state(tournament) -> dict:
    return tournament.setup_wizard if isinstance(tournament.setup_wizard, dict) else {}


def enabled(tournament) -> bool:
    return bool(state(tournament).get("enabled"))


def status(tournament, key: str) -> str:
    """``"done"``, ``"skipped"`` or ``""`` (open)."""
    return state(tournament).get("steps", {}).get(key, "")


def pending(tournament) -> list[Step]:
    """The steps neither done nor skipped: what the banner and the sidebar badge count."""
    if not enabled(tournament):
        return []
    done = state(tournament).get("steps", {})
    return [step for step in STEPS if step.key not in done]


def open_count(tournament) -> int:
    """The setup steps still open: not done, a skipped one included (S25). The one count the
    dashboard banner, the sidebar badge and the to-do list share (``todo_items`` lists exactly
    these steps; the final review is not a to-do)."""
    if not enabled(tournament):
        return 0
    return sum(1 for step in STEPS if step.key != LAST and status(tournament, step.key) != DONE)


def bar_open(tournament) -> bool:
    return enabled(tournament) and not state(tournament).get("closed")


def blockers(tournament, key: str, *, league_count: int | None = None) -> list[tuple[Step, str]]:
    """What a step needs that is missing: ``[(step to go to, reason)]``. Never blocks."""
    out = []
    for need in BY_KEY[key].needs:
        dep = BY_KEY[need]
        number = KEYS.index(need) + 1
        if status(tournament, need) == SKIPPED:
            out.append((dep, f'step {number}, "{dep.label}", was skipped'))
        elif need == "leagues":
            count = tournament.leagues.count() if league_count is None else league_count
            if not count:
                out.append((dep, f'no league is ticked in step {number}, "{dep.label}"'))
    return out


# -- the cursor -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Position:
    step: str
    league: str = ""  # a league code, in the league-settings step only


def league_codes(tournament) -> list[str]:
    return list(tournament.leagues.order_by("order", "name").values_list("abbrev", flat=True))


def positions(tournament, codes: list[str] | None = None) -> list[Position]:
    """Every place the cursor can be: one per step, and one per league in the walk.

    ``codes``: the league codes in order, when the caller already has them (no query then).
    """
    out: list[Position] = []
    for step in STEPS:
        if step.key == WALK:
            codes = league_codes(tournament) if codes is None else codes
            out += [Position(WALK, code) for code in codes] or [Position(WALK)]
        else:
            out.append(Position(step.key))
    return out


def position(tournament) -> Position:
    data = state(tournament)
    key = data.get("current")
    if key not in BY_KEY:
        key = FIRST
    league = data.get("league", "") if key == WALK else ""
    return Position(key, league)


def normalized(tournament, pos: Position, codes: list[str] | None = None) -> Position:
    """``pos`` as one of ``positions``: a league that is gone falls back to the first league."""
    every = positions(tournament, codes)
    if pos in every:
        return pos
    return next((p for p in every if p.step == pos.step), every[0])


def label(pos: Position) -> str:
    step = BY_KEY[pos.step]
    return f"{step.label} ({pos.league})" if pos.league else step.label


def page_url(tournament, pos: Position) -> str:
    """Where a position goes: the step's normal page, or the wizard's own page for a step
    that has none yet."""
    slug = tournament.slug
    step = BY_KEY[pos.step]
    if step.key == WALK:
        if pos.league:
            return reverse("tournament:league_edit", kwargs={"slug": slug, "abbrev": pos.league})
        return reverse("tournament:league_list", kwargs={"slug": slug})
    if step.url_name:
        return reverse(step.url_name, kwargs={"slug": slug})
    return reverse("tournament:setup_step", kwargs={"slug": slug, "key": step.key})


def neighbours(
    tournament, pos: Position, codes: list[str] | None = None
) -> tuple[Position | None, Position | None]:
    every = positions(tournament, codes)
    i = every.index(normalized(tournament, pos, codes))
    return (every[i - 1] if i else None), (every[i + 1] if i + 1 < len(every) else None)


def next_step_position(tournament, step_key: str) -> Position | None:
    """The first position after the whole step ``step_key`` (the walk counted as one)."""
    after = KEYS.index(step_key) + 1
    return next((p for p in positions(tournament) if KEYS.index(p.step) >= after), None)


# -- changing the state ---------------------------------------------------------------------


def _save(tournament, data: dict) -> None:
    tournament.setup_wizard = data
    tournament.save(update_fields=["setup_wizard", "updated_at"])


def _fresh_state(tournament) -> dict:
    """The stored wizard state, read again under a row lock: the in-memory tournament may be
    older than the row (another tab saved since the page loaded), and a change must build on
    what is stored (V5-15)."""
    from django.db import transaction

    from core.models import Tournament

    if tournament.pk is None:
        return state(tournament)
    with transaction.atomic():
        stored = (
            Tournament.objects.select_for_update()
            .filter(pk=tournament.pk)
            .values_list("setup_wizard", flat=True)
            .first()
        )
    return stored if isinstance(stored, dict) else {}


def _update(tournament, **changes) -> dict:
    data = dict(_fresh_state(tournament))
    steps = dict(data.get("steps", {}))
    for key, value in changes.pop("steps", {}).items():
        if value:
            steps[key] = value
        else:
            steps.pop(key, None)
    data["steps"] = steps
    data.update(changes)
    _save(tournament, data)
    return data


def enable(tournament, *, steps: dict | None = None) -> None:
    """Give the tournament a wizard, at the first step. Done when a tournament is created."""
    data = {
        "enabled": True,
        "closed": False,
        "current": FIRST,
        "league": "",
        "steps": dict(steps or {}),
    }
    series = series_meta(tournament)  # a copied setup brings its group-phase counts (V5-18)
    if series:
        data["series"] = series
    _save(tournament, data)


def go(tournament, pos: Position) -> Position:
    """Move the cursor (and open the bar)."""
    pos = normalized(tournament, pos)
    _update(tournament, current=pos.step, league=pos.league, closed=False)
    return pos


def mark(tournament, key: str, value: str) -> None:
    _update(tournament, steps={key: value})


def close(tournament) -> None:
    _update(tournament, closed=True)


def advance(tournament, *, mark_done: bool = True) -> Position:
    """Continue: on to the next league of the walk, else mark the step done and go to the next
    step. At the last step, stays there."""
    here = normalized(tournament, position(tournament))
    _, nxt = neighbours(tournament, here)
    if nxt is not None and nxt.step == here.step:
        return go(tournament, nxt)
    if mark_done:
        mark(tournament, here.step, DONE)
    nxt = next_step_position(tournament, here.step)
    return go(tournament, nxt or here)


def retreat(tournament) -> Position:
    previous, _ = neighbours(tournament, position(tournament))
    return go(tournament, previous or normalized(tournament, position(tournament)))


def skip(tournament) -> Position:
    """Skip the current step (the whole league walk) and go to the next one."""
    here = normalized(tournament, position(tournament))
    mark(tournament, here.step, SKIPPED)
    nxt = next_step_position(tournament, here.step)
    return go(tournament, nxt or here)


# -- the page being shown -------------------------------------------------------------------


def on_step(request, tournament, key: str, *, league: str = "") -> bool:
    """Whether the wizard bar is open on ``key``'s page right now: the cursor is on the step
    (and, in the walk, on this league). A view calls it to decide whether saving goes on."""
    if not bar_open(tournament):
        return False
    if not _is_host_request(request, tournament):
        return False  # only a host moves the wizard: a committee member's save stays put
    here = position(tournament)
    return here.step == key and (key != WALK or here.league == league)


def _is_host_request(request, tournament) -> bool:
    """Whether the request's user holds ``Cap.TOURNAMENT_SETTINGS`` (the wizard is the
    host's). Remembered on the request: a page calls ``on_step`` several times."""
    from core.roles import Cap
    from core.scopes import staff_snapshot

    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    cache = request.__dict__.setdefault("_wizard_host", {})
    if tournament.pk not in cache:
        cache[tournament.pk] = Cap.TOURNAMENT_SETTINGS in staff_snapshot(user, tournament).caps()
    return cache[tournament.pk]


def step_for_page(view_name: str | None, kwargs: dict | None = None) -> str | None:
    """The step whose page ``view_name`` is, if any."""
    full = view_name or ""
    name = full.removeprefix("tournament:")
    for step in STEPS:
        if name in step.pages or full in step.pages:
            return step.key
    return None


def finish(tournament) -> None:
    """Review's Finish: mark the review done and close the bar."""
    _update(tournament, steps={LAST: DONE}, closed=True)


# Per-league setup to-dos a wizard step covers (S20): the league item's last key part, and the
# step that does the same job for every league at once.
COVERED_LEAGUE_TODOS = {"fields": "tables", "teams": "teams", "plan": "stages"}


def covers_league_item(tournament, key: str) -> bool:
    """Whether the league to-do ``key`` ("league:<id>:<part>") is shown by a wizard step's own
    to-do instead, so it is not listed twice. True while the tournament has a wizard and that
    step is not done: a skipped step's to-do stays open, so the job is still listed once. When
    the step is done, the league's own item comes back if its job is still open."""
    if not enabled(tournament) or not key.startswith("league:"):
        return False
    step = COVERED_LEAGUE_TODOS.get(key.rsplit(":", 1)[-1])
    return step is not None and status(tournament, step) != DONE


# -- to-dos -----------------------------------------------------------------------------------


def todo_items(ctx):
    """The wizard's steps as tournament-wide to-do items (S20): open until the step is done,
    so a skipped step's to-do stays open (S25).

    Reads only the tournament row, so it costs no query. ``ctx`` is a ``core.todo.TodoContext``.
    """
    from core.roles import Cap
    from core.todo import PHASE_SETUP

    tournament = ctx.tournament
    items = []
    for step in STEPS if enabled(tournament) else ():
        if step.key == LAST:
            continue
        number = KEYS.index(step.key) + 1
        skipped = status(tournament, step.key) == SKIPPED
        pos = normalized(tournament, Position(step.key))
        items.append(
            ctx.item(
                key=f"wizard:{step.key}",
                league=None,
                stage=None,
                phase=PHASE_SETUP + number,
                step=f"wizard_{step.key}",
                title=f"Setup wizard, step {number}: {step.label}",
                hint="You skipped this step." if skipped else step.lead,
                url=page_url(tournament, pos),
                cap=Cap.TOURNAMENT_SETTINGS,
                required=False,
                due=ctx.event_start,
                done=status(tournament, step.key) == DONE,
            )
        )
    return items


# -- the stage series (step "Stages") --------------------------------------------------------


def series_meta(tournament) -> dict:
    """What the stage series remembers beyond the stages themselves: ``{stage id: {...}}``
    (a group phase's group count, and how a stage takes its teams). Ids are strings."""
    meta = state(tournament).get("series", {})
    return meta if isinstance(meta, dict) else {}


def save_series_meta(tournament, meta: dict) -> None:
    _update(tournament, series=meta)
