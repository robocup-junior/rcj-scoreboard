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

AMBER = "amber"
RED = "red"

FIELD_OVERLAP = "field_overlap"
TEAM_OVERLAP = "team_overlap"
TEAM_REST = "team_rest"
SHORT_NOTICE = "short_notice"
REFEREE_OVERLAP = "referee_overlap"
REFEREE_HOURS = "referee_hours"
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


PLAYED_MATCH_SENTENCE = (
    "This match has already been played. Its result stays; only the schedule record changes."
)


@dataclass(frozen=True)
class WarningKind:
    key: str
    #: Short name: table labels, headings.
    name: str
    level: str
    #: The sentence for a proposed placement (``{placeholders}`` filled by ``sentence``).
    sentence: str
    #: The sentence for a problem already in the stored schedule (``Problem.detail``).
    detail: str = ""
    #: The phrase before a match code in a ripple preview ("... M3").
    collision: str = ""
    #: Auto-place: why a match was left unplaced / what its only slot would cost.
    unplaced: str = ""
    only_fits: str = ""
    #: The server stops it; it is not a confirmation.
    refused: bool = False
    #: A kind of a proposed match placement (the confirm kinds posted back); False for others.
    placement: bool = True
    #: The reason after "... anyway" on the red button (red kinds only).
    button_reason: str = ""
    #: The clash notice's words after "1 match" / "N matches" (``clash_notice``), one and many.
    notice: tuple[str, str] = ("", "")


REGISTRY: dict[str, WarningKind] = {
    kind.key: kind
    for kind in (
        WarningKind(
            FIELD_OVERLAP,
            "Field used by two matches at once",
            RED,
            "The field is already used by another match at this time. "
            "Choose another field or time.",
            detail="the field is used by both matches at the same time",
            collision="uses the same field at the same time as",
            refused=True,
        ),
        WarningKind(
            TEAM_OVERLAP,
            "Team plays two matches at once",
            RED,
            "The {side} team already plays at this time.",
            detail="a team plays in both matches at the same time",
            collision="has a team that also plays in",
            button_reason="a team is in two places at once",
            notice=("puts a team in two places at once", "put a team in two places at once"),
        ),
        WarningKind(
            REFEREE_OVERLAP,
            "Referee is on two matches at once",
            RED,
            "{referee} cannot take this match at this time (inactive, ineligible or already "
            "assigned).",
            detail="a referee is on both matches at the same time",
            collision="has a referee who is on",
            button_reason="a referee cannot take this match then",
        ),
        WarningKind(
            REFEREE_HOURS,
            "Outside the referee's hours",
            RED,
            "{referee} has no hours that cover this match.",
            detail="{referee} has no hours that cover this match.",
            collision="has a referee outside their hours",
            button_reason="the match is outside a referee's hours",
        ),
        WarningKind(
            OUTSIDE_WINDOW,
            "Outside the field's hours",
            RED,
            "The match does not fit inside one of the field's Hours.",
            detail="the match is outside the hours the field is open",
            collision="ends outside the field's hours",
            button_reason="the field is closed then",
        ),
        WarningKind(
            TEAM_REST,
            "Dangerously close to the team's previous/next match",
            AMBER,
            "the {who} would be dangerously close to its previous or next match "
            "(less than {minutes} minutes apart).",
            detail="the team is dangerously close to its previous or next match",
            collision="puts a team dangerously close to its other match around",
            unplaced="A team would be dangerously close to its other match",
            only_fits="only fits if a team is dangerously close to its other match",
            notice=(
                "is dangerously close to a team's other schedule items",
                "are dangerously close to a team's other schedule items",
            ),
        ),
        WarningKind(
            SHORT_NOTICE,
            "Dangerously close to now",
            AMBER,
            "this starts less than {minutes} minutes from now, so the teams get very short notice.",
            detail="starts very soon, so the teams get very short notice",
            collision="starts very soon after",
        ),
        WarningKind(
            PAST_START,
            "Start time already passed",
            AMBER,
            "The start time has already passed.",
            placement=False,
        ),
        WarningKind(
            BLOCKED_PERIOD,
            "During an Avoid calendar item",
            AMBER,
            "this is during an Avoid calendar item: {label}.",
            detail="{label}",
            collision="is during an Avoid calendar item",
        ),
        WarningKind(
            BEFORE_FEEDERS,
            "Starts before the match that feeds it ends",
            AMBER,
            "this starts before the match that feeds it ends.",
            detail="starts before the match that feeds it has ended",
        ),
        WarningKind(
            OFF_GRID,
            "Unaligned slot",
            AMBER,
            "{time} is an unaligned slot: {league} slots start at {anchor} in {minutes} min steps",
            collision="starts off the schedule grid",
        ),
        WarningKind(
            TEAM_EVENT_OVERLAP,
            "Overlaps a calendar item",
            AMBER,
            "this overlaps a calendar item: {what}.",
            detail="{label}",
            collision="overlaps a calendar item with",
            unplaced="Would overlap a calendar item",
        ),
        WarningKind(
            SOFT_BLOCK,
            "During a Try to avoid calendar item",
            AMBER,
            "this is during a Try to avoid calendar item (a time the calendar asks you to try to avoid): {label}.",
            detail="{label}",
            collision="is during a Try to avoid calendar item",
        ),
        WarningKind(
            FIELD_EVENT_OVERLAP,
            "Field held by a calendar item",
            AMBER,
            "the field is held by a calendar item: {label}.",
            detail="{label}",
            collision="is on a field a calendar item holds",
            placement=False,
        ),
        WarningKind(
            TEST_TABLE,
            "Test field",
            AMBER,
            "This is a test field: {name} is not used for matches by automatic scheduling.",
            detail="This is a test field",
            collision="is on a test field",
        ),
        WarningKind(
            PLAYED_MATCH,
            "Match already played",
            RED,
            PLAYED_MATCH_SENTENCE,
            detail=PLAYED_MATCH_SENTENCE,
            collision="has already been played, and is",
        ),
        WarningKind(
            WRONG_LEAGUE_TABLE,
            "Field does not serve this league",
            RED,
            "{table} is not set up for {league} matches (it serves {serves}). The match would "
            "be played on a field meant for other leagues.",
            detail="the match is on a field that does not serve its league",
            collision="is on a field that does not serve the league of",
            button_reason="the field does not serve this league",
        ),
        WarningKind(
            OUTSIDE_TOURNAMENT_DATES,
            "Outside the tournament dates",
            RED,
            "The match would not fit inside the tournament dates ({first} to {last}, {zone}).",
            detail="the match is outside the tournament dates",
            collision="is outside the tournament dates, like",
            button_reason="the match is outside the tournament dates",
        ),
        WarningKind(
            REFEREE_CONFLICT,
            "Referee has a conflict of interest",
            RED,
            "{referee}: {conflict}.",
            detail="a referee has a conflict of interest with this match",
            collision="has a referee with a conflict of interest in",
            button_reason="a referee has a conflict of interest",
        ),
        WarningKind(
            REFEREE_MOVES,
            "Assigned referees will be moved",
            AMBER,
            "{moves} assigned referee{s} that {are} not pinned will be moved.",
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
    AMBER: "This needs your confirmation",
    RED: "This needs a stronger confirmation",
}
#: The red button says why it is stronger.
RED_BUTTON_SUFFIX = ": a team is in two places at once"
PLAYED_BUTTON_SUFFIX = ": the match was already played"


def button_suffix(level, kinds=()) -> str:
    """The red button's reason: the one red kind shown says its own reason; several say so."""
    if level != RED:
        return ""
    red = {k for k in kinds if k in REGISTRY and REGISTRY[k].level == RED}
    if red == {PLAYED_MATCH}:
        return PLAYED_BUTTON_SUFFIX
    if len(red) > 1:
        return ": more than one clash with the schedule"
    reason = REGISTRY[next(iter(red))].button_reason if red else ""
    return f": {reason}" if reason else RED_BUTTON_SUFFIX


LOGGED_NOTE = "the confirmation is logged"


def get(key: str) -> WarningKind:
    return REGISTRY[key]


def name(key: str) -> str:
    kind = REGISTRY.get(key)
    return kind.name if kind else key


def sentence(key: str, **values) -> str:
    return REGISTRY[key].sentence.format(**values)


def referee_moves(moves: int) -> str:
    return sentence(
        REFEREE_MOVES,
        moves=moves,
        s="" if moves == 1 else "s",
        are="is" if moves == 1 else "are",
    )


def _clash_words(key: str, count: int) -> tuple[str, str]:
    one, many = REGISTRY[key].notice
    return ("match", one) if count == 1 else ("matches", many)


def clash_notice(key: str, count: int, where: str) -> str:
    """The shared clash notice (Q5-5, Q6-5): "3 matches are dangerously close to a team's other
    schedule items: SIR Swiss." ``where`` is the league and stage."""
    noun, words = _clash_words(key, count)
    return f"{count} {noun} {words}: {where}."


def clash_todo(key: str, count: int, where: str) -> str:
    """The clash notice as a to-do title: "Resolve 3 matches of SIR Swiss that are ..."."""
    noun, words = _clash_words(key, count)
    return f"Resolve {count} {noun} of {where} that {words}"


def detail(key: str, **values) -> str:
    return REGISTRY[key].detail.format(**values)


def collision(key: str) -> str:
    kind = REGISTRY.get(key)
    return (kind.collision or kind.name) if kind else key


def level_of(keys) -> str | None:
    """``RED`` if any key is red, ``AMBER`` if any is amber, else ``None``."""
    levels = {REGISTRY[k].level for k in keys if k in REGISTRY}
    return RED if RED in levels else AMBER if AMBER in levels else None


def legend() -> str:
    """One sentence on what the two levels mean, built from the registry's names."""
    amber = ", ".join(
        k.name.lower() for k in REGISTRY.values() if k.level == AMBER and k.key in AMBER_KINDS
    )
    return (
        f"A slot with a warning ({amber}) asks you to confirm it; a team in two places at "
        f"once asks for a stronger confirmation. Nothing is lost: {LOGGED_NOTE}."
    )
