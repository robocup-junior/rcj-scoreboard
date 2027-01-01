"""The kinds of soccer to-dos that ``soccer.todo`` builds, with their defaults
(``core.setup.todo_rules``)."""

from core.setup.todo_rules import FIXTURES, REFEREES, RESULTS, SCHEDULE, TEAMS, TodoKind
from soccer.schedule import warnings as registry

KINDS = (
    TodoKind("inspection", "Set the inspection points", TEAMS, due="the first day"),
    TodoKind("surplus_robots", "A team has more robots than allowed", TEAMS, due="the first day"),
    TodoKind("plan", "Plan the stages", FIXTURES, due="the first day"),
    TodoKind("add_teams", "Add teams to a stage", FIXTURES, due="its first match"),
    TodoKind(
        "generate_fixtures", "Generate the fixtures of a stage", FIXTURES, due="its first match"
    ),
    TodoKind(
        "swiss_round",
        "Generate the next Swiss round",
        FIXTURES,
        since="the last result of the stage",
    ),
    TodoKind(
        "swiss_round_ready",
        "A Swiss round is paired but not on the calendar or not published",
        FIXTURES,
        help="As soon as it is paired.",
    ),
    TodoKind(
        "advance", "Advance teams to the next stage", FIXTURES, since="the last result of the stage"
    ),
    TodoKind(
        "shared_place",
        "Teams share a place: set the places by hand",
        FIXTURES,
        since="the last result of the stage",
    ),
    TodoKind(
        "withdrawn_matches",
        "A withdrawn team still has matches",
        FIXTURES,
        help="As soon as a team withdraws.",
    ),
    TodoKind("autoplace", "Schedule a stage on the calendar", SCHEDULE, due="its first match"),
    TodoKind(
        "publish", "Matches of a stage are not published yet", SCHEDULE, due="its first match"
    ),
    TodoKind(
        "publish_changes",
        "Changes of a stage are not published yet",
        SCHEDULE,
        due="its first match",
    ),
    TodoKind("publish_next_round", "Publish the next round", SCHEDULE, due="its first match"),
    TodoKind(
        registry.TEAM_OVERLAP,
        "A team is in two matches at the same time",
        SCHEDULE,
        due="the match",
    ),
    TodoKind(
        registry.TEAM_REST,
        "A team has too little rest between two matches",
        SCHEDULE,
        due="the match",
    ),
    TodoKind(
        "rest_prediction",
        "A later match will leave a team too little rest",
        SCHEDULE,
        help="As soon as the fixtures show it.",
    ),
    TodoKind(
        "outside_hours", "A match is outside the hours of its field", SCHEDULE, due="the match"
    ),
    TodoKind("outside_dates", "A match is outside the tournament dates", SCHEDULE, due="the match"),
    TodoKind(
        "played_untimed",
        "A match was played but has no time",
        SCHEDULE,
        since="its result was saved",
    ),
    TodoKind("match_note", "Review the note on a match", RESULTS, due="the team's next match"),
    TodoKind(
        "publish_final_ranking",
        "Publish the final ranking",
        RESULTS,
        since="the last result of the stage",
    ),
    TodoKind(
        "referees",
        "No referee has entered when they are available",
        REFEREES,
        whole=True,
        due="the first day",
    ),
    TodoKind(
        "referee_conflict",
        "A referee has a conflict of interest in a match",
        REFEREES,
        due="the match",
    ),
)
