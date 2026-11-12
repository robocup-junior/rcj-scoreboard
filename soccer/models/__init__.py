"""Soccer models. Submodules group the tables by concern; import from here."""

from core.audit import audit_register, audit_scope
from soccer.models.awards import AwardScore
from soccer.models.config import (
    _SOCCER_TYPE_FIELD,
    FINAL_THIRD_SIZE,
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_FORMAT_CHOICES,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    PAGE_PLAYOFF_SIZES,
    SINGLE_ROUND_SIZES,
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_RR_LEGS,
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
from soccer.models.inspection import (
    Inspection,
    InspectionChecklist,
    InspectionChecklistItem,
    InspectionChecklistVersion,
    InspectionCondition,
    InspectionCustomItem,
    InspectionMeasurement,
    InspectionPoint,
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
from soccer.models.refplan import RefereePlanDraft, RefereePlanSettings
from soccer.models.schedule import (
    FieldAvailability,
    FieldHoursDay,
    LeagueScheduleOverrides,
    ScheduleTemplate,
)

__all__ = [
    "FINAL_THIRD_SIZE",
    "KNOCKOUT_BRACKET",
    "KNOCKOUT_FINAL_THIRD",
    "KNOCKOUT_FORMAT_CHOICES",
    "KNOCKOUT_PAGE_PLAYOFF",
    "KNOCKOUT_SINGLE_ROUND",
    "PAGE_PLAYOFF_SIZES",
    "SINGLE_ROUND_SIZES",
    "SOCCER_LEAGUE_APP",
    "STAGE_TYPE_ROUND_ROBIN",
    "STAGE_TYPE_SINGLE_ELIM",
    "STAGE_TYPE_SWISS",
    "SUPPORTED_RR_LEGS",
    "SUPPORTED_SE_BRACKET_SIZES",
    "_SOCCER_TYPE_FIELD",
    "AwardScore",
    "FieldAvailability",
    "FieldHoursDay",
    "Inspection",
    "InspectionChecklist",
    "InspectionChecklistItem",
    "InspectionChecklistVersion",
    "InspectionCondition",
    "InspectionCustomItem",
    "InspectionMeasurement",
    "InspectionPoint",
    "LeagueInspectionProfile",
    "LeagueScheduleOverrides",
    "Match",
    "MatchCapabilityToken",
    "MatchReferee",
    "Module",
    "Referee",
    "RefereeAvailability",
    "RefereeLeagueEligibility",
    "RefereePlanDraft",
    "RefereePlanSettings",
    "RefereeTeamConflict",
    "ResultSubmission",
    "Robot",
    "RobotPhoto",
    "ScheduleTemplate",
    "SoccerStageConfig",
    "bracket_size_label",
    "knockout_choice_for",
    "knockout_choices",
    "knockout_label",
    "max_rounds_for",
    "parse_knockout_choice",
    "plays_third_place",
    "robot_photo_path",
]

# Host-only free text (``HostOnlyFieldMixin`` in admin): an edit is logged, its text is not.
_REDACT = "core.audit.redact_for_audit"
_AUDIT_OPTIONS = {
    # ``version`` is an optimistic-lock counter bumped on every save; logging it is noise.
    Match: {"exclude_fields": ["version"]},
    # The match-number counter moves with every new match; the matches' own entries say it all.
    ScheduleTemplate: {"exclude_fields": ["last_match_number"]},
    Referee: {"mask_fields": ["notes"], "mask_callable": _REDACT},
    RefereeTeamConflict: {"mask_fields": ["reason"], "mask_callable": _REDACT},
}

for model, path in (
    (Match, "stage__league__tournament"),
    (ScheduleTemplate, "tournament"),
    (LeagueScheduleOverrides, "league__tournament"),
    (LeagueInspectionProfile, "league__tournament"),
    (Robot, "team__league__tournament"),
    (Module, "tournament"),
    (InspectionCustomItem, "tournament"),
    (InspectionChecklist, "tournament"),
    (InspectionChecklistItem, "checklist__tournament"),
    (InspectionChecklistVersion, "checklist__tournament"),
    (InspectionPoint, "league__tournament"),
    (Inspection, "robot__team__league__tournament"),
    (InspectionMeasurement, "inspection__robot__team__league__tournament"),
    (InspectionCondition, "inspection__robot__team__league__tournament"),
    (RobotPhoto, "robot__team__league__tournament"),
    (Referee, "tournament"),
    (RefereeAvailability, "referee__tournament"),
    (RefereeLeagueEligibility, "referee__tournament"),
    (RefereeTeamConflict, "referee__tournament"),
    (MatchReferee, "match__stage__league__tournament"),
    (SoccerStageConfig, "stage__league__tournament"),
    (RefereePlanSettings, "tournament"),
    (FieldAvailability, "field__tournament"),
    (FieldHoursDay, "field__tournament"),
    (AwardScore, "team__league__tournament"),
):
    audit_register(model, tournament=path, **_AUDIT_OPTIONS.get(model, {}))

# Not auditlog-registered (revokes are bulk updates logged by hand), but scoped for log_change.
audit_scope(MatchCapabilityToken, tournament="match__stage__league__tournament")
