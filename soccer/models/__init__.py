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
from soccer.models.schedule import ScheduleTemplate, VenueAvailability

__all__ = [
    "SOCCER_LEAGUE_APP",
    "STAGE_TYPE_ROUND_ROBIN",
    "STAGE_TYPE_SINGLE_ELIM",
    "STAGE_TYPE_SWISS",
    "SUPPORTED_RR_LEGS",
    "SUPPORTED_SE_BRACKET_SIZES",
    "_SOCCER_TYPE_FIELD",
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
    "VenueAvailability",
    "max_rounds_for",
    "robot_photo_path",
]

for model in (
    Match,
    ScheduleTemplate,
    LeagueInspectionProfile,
    Robot,
    Module,
    Inspection,
    InspectionMeasurement,
    RobotPhoto,
    MatchReferee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    SoccerStageConfig,
    VenueAvailability,
):
    auditlog.register(model)

# The selector and secret hash identify a live bearer credential; the log never holds them.
auditlog.register(MatchCapabilityToken, exclude_fields=["selector", "verifier_hash"])

# Host-only free text (``HostOnlyFieldMixin`` in admin): an edit is logged, its text is not.
_REDACT = "soccer.models.referee.redact_for_audit"
auditlog.register(Referee, mask_fields=["notes"], mask_callable=_REDACT)
auditlog.register(RefereeTeamConflict, mask_fields=["reason"], mask_callable=_REDACT)
