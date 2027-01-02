"""Soccer models. Submodules group the tables by concern; import from here."""

from core.activity.audit import audit_register, audit_scope
from soccer.models.awards import AwardScore
from soccer.models.config import (
    _SOCCER_TYPE_FIELD,
    FINAL_THIRD_SIZE,
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_FORMAT_CHOICES,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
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
from soccer.models.kept_result import KeptResult
from soccer.models.live import LiveEvent, LiveState
from soccer.models.live_feed import ControllerTeam, ControllerUpdate, LiveFeedToken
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

__all__ = [
    "FINAL_THIRD_SIZE",
    "KNOCKOUT_BRACKET",
    "KNOCKOUT_FINAL_THIRD",
    "KNOCKOUT_FORMAT_CHOICES",
    "KNOCKOUT_PAGE_PLAYOFF",
    "KNOCKOUT_SINGLE_ROUND",
    "MAX_RR_LEGS",
    "PAGE_PLAYOFF_SIZES",
    "SINGLE_ROUND_SIZES",
    "SOCCER_LEAGUE_APP",
    "STAGE_TYPE_ROUND_ROBIN",
    "STAGE_TYPE_SINGLE_ELIM",
    "STAGE_TYPE_SWISS",
    "SUPPORTED_SE_BRACKET_SIZES",
    "_SOCCER_TYPE_FIELD",
    "AwardScore",
    "ControllerTeam",
    "ControllerUpdate",
    "FieldAvailability",
    "FieldHoursDay",
    "KeptResult",
    "LeagueScheduleOverrides",
    "LiveEvent",
    "LiveFeedToken",
    "LiveState",
    "Match",
    "MatchCapabilityToken",
    "MatchNoteReview",
    "MatchReferee",
    "Module",
    "Referee",
    "RefereeLeagueEligibility",
    "RefereePlanDraft",
    "RefereePlanSettings",
    "RefereeTeamConflict",
    "ResultSubmission",
    "ScheduleTemplate",
    "SoccerStageConfig",
    "bracket_size_label",
    "knockout_choice_for",
    "knockout_choices",
    "knockout_label",
    "max_rounds_for",
    "parse_knockout_choice",
    "plays_third_place",
]

# Host-only free text (``HostOnlyFieldMixin`` in admin): an edit is logged, its text is not.
_REDACT = "core.activity.audit.redact_for_audit"
_AUDIT_OPTIONS = {
    # ``version`` is an optimistic-lock counter bumped on every save; logging it is noise.
    # ``tournament`` is copied from the stage, which the entry names already.
    Match: {"exclude_fields": ["version", "tournament"]},
    # Worked out when the referee is assigned; the entry says who was assigned.
    MatchReferee: {"exclude_fields": ["hours_covered"]},
    # The match-number counter moves with every new match; the matches' own entries say it all.
    ScheduleTemplate: {"exclude_fields": ["last_match_number"]},
    MatchNoteReview: {"mask_fields": ["reviewed_comment", "note"], "mask_callable": _REDACT},
    KeptResult: {"exclude_fields": ["idempotency_key"]},
    LiveFeedToken: {"exclude_fields": ["selector", "verifier_hash", "last_used_at"]},
    RefereeTeamConflict: {"mask_fields": ["reason"], "mask_callable": _REDACT},
}

for model, path in (
    (Match, "stage__league__tournament"),
    (ScheduleTemplate, "tournament"),
    (LeagueScheduleOverrides, "league__tournament"),
    (Module, "tournament"),
    (Referee, "tournament"),
    (RefereeLeagueEligibility, "referee__tournament"),
    (RefereeTeamConflict, "referee__tournament"),
    (MatchNoteReview, "match__stage__league__tournament"),
    (MatchReferee, "match__stage__league__tournament"),
    (KeptResult, "match__stage__league__tournament"),
    (SoccerStageConfig, "stage__league__tournament"),
    (RefereePlanSettings, "tournament"),
    (FieldAvailability, "field__tournament"),
    (FieldHoursDay, "field__tournament"),
    (AwardScore, "team__league__tournament"),
    # Minting and revoking are logged; the secret's hash and each send are not.
    (LiveFeedToken, "tournament"),
    (ControllerTeam, "league__tournament"),
):
    audit_register(model, tournament=path, **_AUDIT_OPTIONS.get(model, {}))

# Not auditlog-registered (revokes are bulk updates logged by hand), but scoped for log_change.
audit_scope(MatchCapabilityToken, tournament="match__stage__league__tournament")
# Only the events that change the score are logged, by ``soccer.services.live_events``.
audit_scope(LiveEvent, tournament="match__stage__league__tournament")
