"""The one list of schedule warnings: a key, a short name, the sentences and a level.

Every schedule editor (match edit, stage board, ripple, rest clashes, auto-place, referee
plan, Advance placement) and ``schedule_problems.Problem.detail`` read their words from
here, so a sentence is changed in one place. This module imports nothing from ``soccer`` so
that any module can use it.

Levels (decision M-C4b):

* ``AMBER``: a soft warning. The host confirms with a "... anyway" button.
* ``RED``: a stronger confirmation. The same team in two places at once. Saved only with an
  explicit red confirmation (``confirm_red``), which an amber confirmation never covers.

``refused`` marks what the server still stops, because it cannot physically happen (two
matches on one field at one time) or is not decided yet (see the report's open questions).
A refused kind is listed red: it is the strongest thing the screens can say.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.text import format_lazy
from django.utils.translation import get_language, gettext, ngettext, ngettext_lazy
from django.utils.translation import gettext_lazy as _

from core.i18n.catalogs import ENGLISH

AMBER = "amber"
RED = "red"

FIELD_OVERLAP = "field_overlap"
TEAM_OVERLAP = "team_overlap"
TEAM_REST = "team_rest"
SHORT_NOTICE = "short_notice"
REFEREE_OVERLAP = "referee_overlap"
BLOCKED_PERIOD = "blocked_period"
BEFORE_FEEDERS = "before_feeders"
OUTSIDE_WINDOW = "outside_window"
# The grid warning is not a stored schedule problem, only a placement warning.
OFF_GRID = "off_grid"
# Calendar events (step 3): a team event or a soft block in the way of a placement.
TEAM_EVENT_OVERLAP = "team_event_overlap"
SOFT_BLOCK = "soft_block"
# A test table (step 5): a host may place a match there on purpose, auto-place never does.
TEST_TABLE = "test_table"
# Only a stored problem: a match on a table an event holds (not a placement kind).
FIELD_EVENT_OVERLAP = "field_event_overlap"
# The referee plan is not a placement: applying it can move referees that are not pinned.
REFEREE_MOVES = "referee_moves"
# A played match moved or given referees (W-3): never blocked, always the red confirmation.
PLAYED_MATCH = "played_match"
# Decision Q3 (2026-11-05): what the server used to refuse is now a red, strong confirmation.
WRONG_LEAGUE_TABLE = "wrong_league_table"
OUTSIDE_TOURNAMENT_DATES = "outside_tournament_dates"
REFEREE_CONFLICT = "referee_conflict"
# Filling a planned row whose start time is already in the past (Q53 b). Confirmed with the
# short-notice confirmation, so it is not a placement kind of its own.
PAST_START = "past_start"


PLAYED_MATCH_SENTENCE = _(
    "This match has already been played. Its result stays; only the schedule record changes."
)


@dataclass(frozen=True)
class WarningKind:
    key: str
    #: Short name: table labels, headings.
    name: str
    level: str
    #: The sentence for a proposed placement (``%(placeholders)s`` filled by ``sentence``), or
    #: one per team it can name (keyed by the ``side`` or ``who`` that ``sentence`` gets).
    sentence: str | dict[str, str]
    #: The sentence for a problem already in the stored schedule (``Problem.detail``).
    detail: str = ""
    #: The phrase of a ripple preview; ``%(other)s`` is the code of the match in the way.
    collision: str = ""
    #: Auto-place: why a match was left unplaced.
    unplaced: str = ""
    #: The server stops it; it is not a confirmation.
    refused: bool = False
    #: A kind of a proposed match placement (the confirm kinds posted back); False for others.
    placement: bool = True
    #: The reason after "... anyway" on the red button (red kinds only).
    button_reason: str = ""


_TWO_PLACES = _("a team is in two places at once")

_BOTH_TEAMS = "home and away teams"  # not translated

REGISTRY: dict[str, WarningKind] = {
    kind.key: kind
    for kind in (
        WarningKind(
            FIELD_OVERLAP,
            _("Field used by two matches at once"),
            RED,
            _(
                "The field is already used by another match at this time. "
                "Choose another field or time."
            ),
            detail=_("the field is used by both matches at the same time"),
            collision=_("uses the same field at the same time as %(other)s"),
            refused=True,
        ),
        WarningKind(
            TEAM_OVERLAP,
            _("Team plays two matches at once"),
            RED,
            {
                "home": _("The home team already plays at this time."),
                "away": _("The away team already plays at this time."),
            },
            detail=_("a team plays in both matches at the same time"),
            collision=_("has a team that also plays in %(other)s"),
            button_reason=_TWO_PLACES,
        ),
        WarningKind(
            REFEREE_OVERLAP,
            _("Referee is on two matches at once"),
            RED,
            _(
                "%(referee)s cannot take this match at this time (inactive, unavailable, "
                "ineligible or already assigned)."
            ),
            detail=_("a referee is on both matches at the same time"),
            collision=_("has a referee who is on %(other)s"),
            button_reason=_("a referee cannot take this match then"),
        ),
        WarningKind(
            OUTSIDE_WINDOW,
            _("Outside the field's hours"),
            RED,
            _("The match does not fit inside one of the field's Hours."),
            detail=_("the match is outside the hours the field is open"),
            collision=_("ends outside the field's hours"),
            button_reason=_("the field is closed then"),
        ),
        WarningKind(
            TEAM_REST,
            _("Dangerously close to the team's previous/next match"),
            AMBER,
            {
                "home team": _(
                    "the home team would be dangerously close to its previous or next match "
                    "(less than %(minutes)s minutes apart)."
                ),
                "away team": _(
                    "the away team would be dangerously close to its previous or next match "
                    "(less than %(minutes)s minutes apart)."
                ),
                _BOTH_TEAMS: _(
                    "the home and away teams would be dangerously close to its previous or next "
                    "match (less than %(minutes)s minutes apart)."
                ),
            },
            detail=_("the team is dangerously close to its previous or next match"),
            collision=_("puts a team dangerously close to its other match around %(other)s"),
            unplaced=_("A team would be dangerously close to its other match"),
        ),
        WarningKind(
            SHORT_NOTICE,
            _("Dangerously close to now"),
            AMBER,
            _(
                "this starts less than %(minutes)s minutes from now, so the teams get very short "
                "notice."
            ),
            detail=_("starts very soon, so the teams get very short notice"),
            collision=_("starts very soon after"),
        ),
        WarningKind(
            PAST_START,
            _("Start time already passed"),
            AMBER,
            _("The start time has already passed."),
            placement=False,
        ),
        WarningKind(
            BLOCKED_PERIOD,
            _("During an Avoid calendar item"),
            AMBER,
            _("this is during an Avoid calendar item: %(label)s."),
            detail="%(label)s",
            collision=_("is during an Avoid calendar item"),
        ),
        WarningKind(
            BEFORE_FEEDERS,
            _("Starts before the match that feeds it ends"),
            AMBER,
            _("this starts before the match that feeds it ends."),
            detail=_("starts before the match that feeds it has ended"),
        ),
        WarningKind(
            OFF_GRID,
            _("Unaligned slot"),
            AMBER,
            _(
                "%(time)s is an unaligned slot: %(league)s slots start at %(anchor)s in "
                "%(minutes)s min steps"
            ),
            collision=_("starts off the schedule grid"),
        ),
        WarningKind(
            TEAM_EVENT_OVERLAP,
            _("Overlaps a calendar item"),
            AMBER,
            _("this overlaps a calendar item: %(what)s."),
            detail="%(label)s",
            collision=_("overlaps a calendar item with"),
            unplaced=_("Would overlap a calendar item"),
        ),
        WarningKind(
            SOFT_BLOCK,
            _("During a Try to avoid calendar item"),
            AMBER,
            _(
                "this is during a Try to avoid calendar item (a time the calendar asks you to "
                "try to avoid): %(label)s."
            ),
            detail="%(label)s",
            collision=_("is during a Try to avoid calendar item"),
        ),
        WarningKind(
            FIELD_EVENT_OVERLAP,
            _("Field held by a calendar item"),
            AMBER,
            _("the field is held by a calendar item: %(label)s."),
            detail="%(label)s",
            collision=_("is on a field a calendar item holds"),
            placement=False,
        ),
        WarningKind(
            TEST_TABLE,
            _("Test field"),
            AMBER,
            _("This is a test field: %(name)s is not used for matches by automatic scheduling."),
            detail=_("This is a test field"),
            collision=_("is on a test field"),
        ),
        WarningKind(
            PLAYED_MATCH,
            _("Match already played"),
            RED,
            PLAYED_MATCH_SENTENCE,
            detail=PLAYED_MATCH_SENTENCE,
            collision=_("has already been played, and is"),
        ),
        WarningKind(
            WRONG_LEAGUE_TABLE,
            _("Field does not serve this league"),
            RED,
            _(
                "%(table)s is not set up for %(league)s matches (it serves %(serves)s). The match "
                "would be played on a field meant for other leagues."
            ),
            detail=_("the match is on a field that does not serve its league"),
            collision=_("is on a field that does not serve the league of"),
            button_reason=_("the field does not serve this league"),
        ),
        WarningKind(
            OUTSIDE_TOURNAMENT_DATES,
            _("Outside the tournament dates"),
            RED,
            _(
                "The match would not fit inside the tournament dates (%(first)s to %(last)s, "
                "%(zone)s)."
            ),
            detail=_("the match is outside the tournament dates"),
            collision=_("is outside the tournament dates, like"),
            button_reason=_("the match is outside the tournament dates"),
        ),
        WarningKind(
            REFEREE_CONFLICT,
            _("Referee has a conflict of interest"),
            RED,
            "%(referee)s: %(conflict)s.",
            detail=_("a referee has a conflict of interest with this match"),
            collision=_("has a referee with a conflict of interest in"),
            button_reason=_("a referee has a conflict of interest"),
        ),
        WarningKind(
            REFEREE_MOVES,
            _("Assigned referees will be moved"),
            AMBER,
            ngettext_lazy(
                "%(moves)s assigned referee that is not pinned will be moved.",
                "%(moves)s assigned referees that are not pinned will be moved.",
                "moves",
            ),
            placement=False,
        ),
    )
}

#: Kinds a host may confirm when placing: amber ones (one button) and red ones (stronger).
AMBER_KINDS = frozenset(
    k.key for k in REGISTRY.values() if k.level == AMBER and k.placement and not k.refused
)
RED_CONFIRMABLE_KINDS = frozenset(
    k.key for k in REGISTRY.values() if k.level == RED and k.placement and not k.refused
)
CONFIRMABLE_KINDS = AMBER_KINDS | RED_CONFIRMABLE_KINDS


def confirmed_from_post(post) -> frozenset:
    """The warning kinds a confirmation covers: those posted back with the confirm button.

    The amber button (``confirm_blocked``) covers amber kinds only. A red kind (a team in two
    places at once) needs the stronger button (``confirm_red``). A bare confirmation without
    posted kinds accepts nothing, so only warnings the host was shown are ever waved through.
    """
    posted = frozenset(post.getlist("confirm_kinds"))
    if post.get("confirm_red") == "1":
        return posted & CONFIRMABLE_KINDS
    if post.get("confirm_blocked") == "1":
        return posted & AMBER_KINDS
    return frozenset()


HEADINGS = {
    AMBER: _("This needs your confirmation"),
    RED: _("This needs a stronger confirmation"),
}
#: The red button says why it is stronger.
RED_BUTTON_SUFFIX = format_lazy(": {}", _TWO_PLACES)
PLAYED_BUTTON_SUFFIX = format_lazy(": {}", _("the match was already played"))


def button_suffix(level, kinds=()) -> str:
    """The red button's reason: the one red kind shown says its own reason; several say so."""
    if level != RED:
        return ""
    red = {k for k in kinds if k in REGISTRY and REGISTRY[k].level == RED}
    if red == {PLAYED_MATCH}:
        return str(PLAYED_BUTTON_SUFFIX)
    if len(red) > 1:
        return ": " + gettext("more than one clash with the schedule")
    reason = REGISTRY[next(iter(red))].button_reason if red else ""
    return f": {reason}" if reason else str(RED_BUTTON_SUFFIX)


def get(key: str) -> WarningKind:
    return REGISTRY[key]


def name(key: str) -> str:
    kind = REGISTRY.get(key)
    return str(kind.name) if kind else key


def sentence(key: str, **values) -> str:
    text = REGISTRY[key].sentence
    if isinstance(text, dict):
        text = text[values.get("side") or values["who"]]
    return text % values


def referee_moves(moves: int) -> str:
    return sentence(REFEREE_MOVES, moves=moves)


def clash_notice(key: str, count: int, where: str) -> str:
    """The shared clash notice (Q5-5, Q6-5): "3 matches are dangerously close to a team's other
    schedule items: SIR Swiss." ``key`` is ``TEAM_OVERLAP`` or ``TEAM_REST``, ``where`` the
    league and stage."""
    if key == TEAM_OVERLAP:
        text = ngettext(
            "%(count)s match puts a team in two places at once: %(where)s.",
            "%(count)s matches put a team in two places at once: %(where)s.",
            count,
        )
    else:
        text = ngettext(
            "%(count)s match is dangerously close to a team's other schedule items: %(where)s.",
            "%(count)s matches are dangerously close to a team's other schedule items: %(where)s.",
            count,
        )
    return text % {"count": count, "where": where}


def clash_todo(key: str, count: int, where: str) -> str:
    """The clash notice as a to-do title: "Resolve 3 matches of SIR Swiss that are ..."."""
    if key == TEAM_OVERLAP:
        text = ngettext(
            "Resolve %(count)s match of %(where)s that puts a team in two places at once",
            "Resolve %(count)s matches of %(where)s that put a team in two places at once",
            count,
        )
    else:
        text = ngettext(
            "Resolve %(count)s match of %(where)s that is dangerously close to a team's other "
            "schedule items",
            "Resolve %(count)s matches of %(where)s that are dangerously close to a team's other "
            "schedule items",
            count,
        )
    return text % {"count": count, "where": where}


def detail(key: str, **values) -> str:
    return REGISTRY[key].detail % values


def collision(key: str, other: str = "") -> str:
    """The phrase of a ripple preview; ``other`` is the code of the match in the way, if any."""
    kind = REGISTRY.get(key)
    return ((kind.collision or kind.name) % {"other": other}).rstrip() if kind else key


def level_of(keys) -> str | None:
    """``RED`` if any key is red, ``AMBER`` if any is amber, else ``None``."""
    levels = {REGISTRY[k].level for k in keys if k in REGISTRY}
    return RED if RED in levels else AMBER if AMBER in levels else None


def legend() -> str:
    """One sentence on what the two levels mean, built from the registry's names."""
    amber = ", ".join(
        str(k.name) for k in REGISTRY.values() if k.level == AMBER and k.key in AMBER_KINDS
    )
    if get_language() == ENGLISH:  # other languages keep the capitals of their nouns
        amber = amber.lower()
    return gettext(
        "A slot with a warning (%(warnings)s) asks you to confirm it; a team in two places at "
        "once asks for a stronger confirmation. Nothing is lost: the confirmation is logged."
    ) % {"warnings": amber}
