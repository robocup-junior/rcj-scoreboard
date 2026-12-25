"""Soccer models. Submodules group the tables by concern; import from here."""

from core.activity.audit import audit_register, audit_scope
from core.activity.tags import ACCESS, GAMEPLAY, Tags
from soccer.models.awards import AwardScore
from soccer.models.config import (
    _SOCCER_TYPE_FIELD,
    FINAL_THIRD_SIZE,
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_FORMAT_CHOICES,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    KNOCKOUT_SIZES,
    MAX_RR_LEGS,
    PAGE_PLAYOFF_SIZES,
    SINGLE_ROUND_SIZES,
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_SE_BRACKET_SIZES,
    SoccerStageConfig,
    bracket_size_label,
    knockout_choice_for,
    knockout_choices,
    knockout_label,
    max_rounds_for,
    parse_knockout_choice,
    plays_third_place,
)
from soccer.models.match import Match
from soccer.models.module import Module
from soccer.models.referee import (
    MatchReferee,
    Referee,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.models.referee_app import MatchCapabilityToken, ResultSubmission
from soccer.models.refplan import RefereePlanDraft, RefereePlanSettings
from soccer.models.schedule import (
    FieldAvailability,
    FieldHoursDay,
    LeagueScheduleOverrides,
    ScheduleTemplate,
)
from soccer.models.team_notes import MatchNoteReview

_MATCH_SCOPE = "match__stage__league__tournament"
#: An entry about a match's row involves both teams and names the match.
_OF_MATCH = {
    "teams": ("match__home_team_id", "match__away_team_id"),
    "match": "match_id",
    "match_code": "match__code",
}

audit_register(
    Match,
    tournament="stage__league__tournament",
    # ``version`` is an optimistic-lock counter bumped on every save; logging it is noise.
    # ``tournament`` is copied from the stage, which the entry names already.
    exclude=["version", "tournament"],
    # A result or reschedule involves the referees assigned then.
    tags=Tags(GAMEPLAY, referees=("match_referees__referee_id",), match="pk", match_code="code"),
)
# The match-number counter moves with every new match; the matches' own entries say it all.
audit_register(ScheduleTemplate, exclude=["last_match_number"])
audit_register(LeagueScheduleOverrides, tournament="league__tournament")
# A module is setup, but one assigned or replaced during a game also involves the match, and one
# taken off a robot still involves the team it left.
audit_register(
    Module,
    tags=Tags(
        leagues=("robot__team__league_id",),
        teams=("robot__team_id",),
        write_context="soccer.activity_context:module_context",
        replaced={
            "robot": ("inspection.Robot", {"team_ids": "team_id", "league_ids": "team__league_id"})
        },
    ),
)
audit_register(Referee, RefereePlanSettings)
audit_register(RefereeLeagueEligibility, tournament="referee__tournament")
# Host-only free text (``RefereeTeamConflictAdmin``): an edit is logged, its text is not.
audit_register(RefereeTeamConflict, tournament="referee__tournament", mask=["reason"])
audit_register(
    MatchNoteReview,
    tournament=_MATCH_SCOPE,
    mask=["reviewed_comment", "note"],
    tags=Tags(GAMEPLAY, **_OF_MATCH),
)
audit_register(
    MatchReferee,
    tournament=_MATCH_SCOPE,
    tags=Tags(GAMEPLAY, **_OF_MATCH, fields=("match__field_id",)),
)
audit_register(SoccerStageConfig, tournament="stage__league__tournament")
audit_register(
    FieldAvailability,
    FieldHoursDay,
    tournament="field__tournament",
    tags=Tags(leagues=("field__leagues__id",)),
)
audit_register(AwardScore, tournament="team__league__tournament")
# Not auditlog-registered (revokes are bulk updates logged by hand), but scoped for log_change.
audit_scope(MatchCapabilityToken, tournament=_MATCH_SCOPE, tags=Tags(ACCESS, **_OF_MATCH))
