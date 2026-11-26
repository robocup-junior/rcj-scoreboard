"""Core models. Submodules group the tables by concern; import from here.

This package also imports the models that live in core's domain packages, so
``from core.models import X`` works for every ``core`` model, and registers them all
for the audit log.
"""

from core.activity.audit import audit_register, audit_register_site, audit_scope
from core.models.field import (
    OTHER_TABLE_TYPE,
    TABLE_TYPE_CHOICES,
    Field,
    FieldType,
    _leagues_error,
)
from core.models.hours import TimeWindow, tournament_tz, validate_timezone
from core.models.joining import (
    JOIN_CODE_ALPHABET,
    JoinLink,
    VolunteerRequest,
    generate_join_code,
    normalize_join_code,
)
from core.models.league import (
    SOCCER_GOAL_DIFF_CAP_DEFAULT,
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    TIEBREAK_CRITERIA,
    TIEBREAK_ORDER_DEFAULT,
    League,
    LeagueScoring,
    default_tiebreak_order,
    validate_tiebreak_order,
)
from core.models.stage import PlaceOverride, QualifyOverride, Stage, StageEntry, StageRound
from core.models.team import (
    ContactKind,
    Team,
    TeamContact,
    new_portal_token,
    normalize_discord,
    normalize_phone,
)
from core.models.tournament import (
    OrganizerRequest,
    StaffGrant,
    Tournament,
    TournamentMembership,
)
from core.models.ui_state import PendingToast, TodoDismissal, UserPreference
from core.models.users import RegionAdmin, User, UserManager

__all__ = [
    "JOIN_CODE_ALPHABET",
    "OTHER_TABLE_TYPE",
    "SOCCER_GOAL_DIFF_CAP_DEFAULT",
    "SOCCER_POINTS_DRAW_DEFAULT",
    "SOCCER_POINTS_LOSS_DEFAULT",
    "SOCCER_POINTS_WIN_DEFAULT",
    "TABLE_TYPE_CHOICES",
    "TIEBREAK_CRITERIA",
    "TIEBREAK_ORDER_DEFAULT",
    "CalendarExportLink",
    "ContactKind",
    "EventCategory",
    "Field",
    "FieldType",
    "JoinLink",
    "League",
    "LeagueScoring",
    "MailTemplate",
    "Mailing",
    "NotificationOptIn",
    "NotificationRecipientState",
    "NotificationSettings",
    "NotifiedItemState",
    "NotifierStatus",
    "OrganizerRequest",
    "OutboundEmail",
    "PendingToast",
    "PlaceOverride",
    "QualifyOverride",
    "RegionAdmin",
    "ReminderRule",
    "ShortLink",
    "StaffGrant",
    "Stage",
    "StageEntry",
    "StageRound",
    "Team",
    "TeamContact",
    "TeamEvent",
    "TeamFollow",
    "TimeWindow",
    "TodoDismissal",
    "Tournament",
    "TournamentMembership",
    "User",
    "UserManager",
    "UserPreference",
    "Volunteer",
    "VolunteerAssignment",
    "VolunteerEvent",
    "VolunteerRequest",
    "VolunteerRole",
    "_leagues_error",
    "default_tiebreak_order",
    "generate_join_code",
    "new_portal_token",
    "normalize_discord",
    "normalize_join_code",
    "normalize_phone",
    "tournament_tz",
    "validate_tiebreak_order",
    "validate_timezone",
]

for _model, _path in (
    (Tournament, "self"),
    (PlaceOverride, "stage__league__tournament"),
    (QualifyOverride, "stage__league__tournament"),
    (League, "tournament"),
    (Stage, "league__tournament"),
    (StageEntry, "stage__league__tournament"),
    (StageRound, "stage__league__tournament"),
    (StaffGrant, "tournament"),
    (TournamentMembership, "tournament"),
    (TodoDismissal, "tournament"),
):
    audit_register(_model, tournament=_path)
audit_register(Team, tournament="league__tournament")
audit_register(ContactKind, tournament="tournament")
# A contact's Discord handle and phone are masked: the trail says they were set, changed or
# cleared, never what they were (#384). The email stays readable, for tracing.
audit_register(
    TeamContact,
    tournament="team__league__tournament",
    mask_fields=["discord_handle", "phone"],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(Field, tournament="tournament", m2m_fields={"leagues"})
audit_register(VolunteerRequest, tournament="tournament", m2m_fields={"leagues", "can_leagues"})
# The code is a credential, so it never reaches the log.
audit_register(JoinLink, tournament="tournament", exclude_fields=["code"])
# Above any tournament: their entries are site-scoped (core.activity.audit.SITE_MODELS). The password
# hash never reaches the log, a login is not a change to the account, and the sidebar's
# sport order is personal UI state.
audit_register_site(User, exclude_fields=["password", "last_login", "nav_sport_order"])
audit_register_site(RegionAdmin)
# A request exists before its tournament does (it is approved into one), so it is site-scoped.
audit_register_site(OrganizerRequest)

# Bare imports so migration autodetection sees models living in feature modules.
# The order matters, so isort is off: ``core.shorturl`` reaches ``core.scopes``, which
# imports ``Volunteer`` back from this package, so the volunteer models come first.
# isort: off
from core.volunteers.models import (  # noqa: E402
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerRole,
)
from core.ical.models import (  # noqa: E402
    CalendarExportLink,
)
from core.mail.models import Mailing, MailTemplate, OutboundEmail  # noqa: E402
from core.notifications.models import (  # noqa: E402
    NotificationOptIn,
    NotificationRecipientState,
    NotificationSettings,
    NotifiedItemState,
    NotifierStatus,
    ReminderRule,
    TeamFollow,
)
from core.shorturl import ShortLink  # noqa: E402
from core.team_events.models import EventCategory, TeamEvent  # noqa: E402
# isort: on

audit_register(NotificationSettings, tournament="tournament")
# A short link sits above any tournament, so its entries are site-scoped (user OK 2026-11-07,
# ML-09 b). The click counter changes on every visit and is not a change by a person.
audit_register_site(ShortLink, exclude_fields=["click_count"])
# Message templates are audited per tournament (user OK 2026-11-07, ML-09 b). The built-in rows
# without a tournament write no entry; W3-M2-fu copies them into every tournament.
audit_register(MailTemplate, tournament="tournament", unscoped_rows=True)
# A visitor following a team: the address is masked, like a volunteer's personal fields; the
# manage token is a bearer secret and ``events`` is the follow's own trail (user OK 2026-11-07,
# ML-09 b).
audit_register(
    TeamFollow,
    tournament="tournament",
    exclude_fields=["token", "events"],
    mask_fields=["email"],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(Mailing, tournament="tournament")
# The send log is its own record: no automatic entries for every status change, but the
# host's "Send now" / "Don't send" on Outgoing mails writes an entry by hand (``log_change``).
audit_scope(OutboundEmail, tournament="tournament")
audit_register(ReminderRule, tournament="tournament")
# Contact and mentor emails stay readable in the log, so "why wasn't I notified" can be traced.
audit_register(NotificationOptIn, tournament="tournament", exclude_fields=["manage_token"])
audit_register(
    TeamEvent,
    tournament="tournament",
    m2m_fields={"leagues", "teams", "staff_referees", "staff_users", "fields"},
)
# The token is a bearer secret and a poll is not a change: neither reaches the log. Creating,
# rotating (``rotated_at``) and revoking are logged.
audit_register(
    CalendarExportLink, tournament="tournament", exclude_fields=["token", "last_used_at"]
)
audit_register(EventCategory, tournament="tournament")
audit_register(FieldType, tournament="tournament")
audit_register(VolunteerRole, tournament="tournament")
audit_register(VolunteerEvent, tournament="tournament")
audit_register(VolunteerAssignment, tournament="volunteer__tournament")
# A volunteer's personal data (gender, age, country, the ID in the source system) and free text (notes, preferences) is
# masked like a referee's notes: the trail says it was set, changed or cleared, never what
# it says, so the log holds no more of it than the name and contact a host already sees.
audit_register(
    Volunteer,
    tournament="tournament",
    m2m_fields={"experience"},
    mask_fields=["gender", "age", "country", "notes", "preferences", "external_id"],
    mask_callable="core.activity.audit.redact_for_audit",
)
