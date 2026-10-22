"""Soccer models. Submodules group the tables by concern; import from here."""

from auditlog.registry import auditlog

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
from soccer.models.schedule import FieldAvailability, LeagueScheduleOverrides, ScheduleTemplate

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
    "LeagueScheduleOverrides",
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

for model in (
    Match,
    ScheduleTemplate,
    LeagueScheduleOverrides,
    LeagueInspectionProfile,
    Robot,
    Module,
    Inspection,
    InspectionMeasurement,
    RobotPhoto,
):
    auditlog.register(model)
