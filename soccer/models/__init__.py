"""Soccer models. Submodules group the tables by concern; import from here."""

from core.audit import audit_register, audit_scope
from soccer.models.config import (
    _SOCCER_TYPE_FIELD,
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_RR_LEGS,
    SUPPORTED_SE_BRACKET_SIZES,
    SoccerStageConfig,
    max_rounds_for,
)
from soccer.models.inspection import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Module,
    Robot,
    RobotPhoto,
    robot_photo_path,
)
from soccer.models.match import Match
from soccer.models.referee import (
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.models.referee_app import MatchCapabilityToken, ResultSubmission
from soccer.models.schedule import FieldAvailability, ScheduleTemplate

__all__ = [
    "SOCCER_LEAGUE_APP",
    "STAGE_TYPE_ROUND_ROBIN",
    "STAGE_TYPE_SINGLE_ELIM",
    "STAGE_TYPE_SWISS",
    "SUPPORTED_RR_LEGS",
    "SUPPORTED_SE_BRACKET_SIZES",
    "_SOCCER_TYPE_FIELD",
    "FieldAvailability",
    "Inspection",
    "InspectionMeasurement",
    "LeagueInspectionProfile",
    "Match",
    "MatchCapabilityToken",
    "MatchReferee",
    "Module",
    "Referee",
    "RefereeAvailability",
    "RefereeLeagueEligibility",
    "RefereeTeamConflict",
    "ResultSubmission",
    "Robot",
    "RobotPhoto",
    "ScheduleTemplate",
    "SoccerStageConfig",
    "max_rounds_for",
    "robot_photo_path",
]

for model, path in (
    (Match, "stage__league__tournament"),
    (ScheduleTemplate, "tournament"),
    (LeagueInspectionProfile, "league__tournament"),
    (Robot, "team__league__tournament"),
    (Module, "tournament"),
    (Inspection, "robot__team__league__tournament"),
    (InspectionMeasurement, "inspection__robot__team__league__tournament"),
    (RobotPhoto, "robot__team__league__tournament"),
    (Referee, "tournament"),
    (RefereeAvailability, "referee__tournament"),
    (RefereeLeagueEligibility, "referee__tournament"),
    (RefereeTeamConflict, "referee__tournament"),
    (MatchReferee, "match__stage__league__tournament"),
):
    # ``version`` is an optimistic-lock counter bumped on every save; logging it is noise.
    extra = {"exclude_fields": ["version"]} if model is Match else {}
    audit_register(model, tournament=path, **extra)

# Not auditlog-registered (revokes are bulk updates logged by hand), but scoped for log_change.
audit_scope(MatchCapabilityToken, tournament="match__stage__league__tournament")
