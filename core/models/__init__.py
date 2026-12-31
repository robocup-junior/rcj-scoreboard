"""Core models. Submodules group the tables by concern; import from here.

This package also imports the models that live in core's domain packages, so
``from core.models import X`` works for every ``core`` model, and registers them all
for the audit log.
"""

from core.activity.audit import audit_register, audit_register_site, audit_scope
from core.models.field import (
    OTHER_TABLE_TYPE,
    Field,
    FieldType,
    _leagues_error,
)
from core.models.hours import TimeWindow, tournament_tz, validate_timezone
from core.models.joining import (
    JOIN_CODE_ALPHABET,
    JoinLink,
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
from core.models.screens import HiddenReadyDisplay, Screen, ScreenConfig, ScreenGroup
from core.models.site import SiteSettings
from core.models.stage import PlaceOverride, QualifyOverride, Stage, StageEntry, StageRound
from core.models.team import (
    ContactKind,
    Team,
    TeamContact,
    normalize_discord,
    normalize_phone,
)
from core.models.tournament import (
    OrganizerRequest,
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
    "TIEBREAK_CRITERIA",
    "TIEBREAK_ORDER_DEFAULT",
    "AccommodationBlock",
    "AccommodationRequest",
    "ApplicationMarker",
    "BackupRun",
    "BadgeKind",
    "BadgeLayout",
    "CalendarExportLink",
    "Checkin",
    "CheckinPoint",
    "ContactKind",
    "CustomBadge",
    "Enquiry",
    "EnquiryMailbox",
    "EnquiryMessage",
    "EventCategory",
    "Field",
    "FieldType",
    "FormText",
    "HiddenReadyDisplay",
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
    "PastTournament",
    "PendingToast",
    "Person",
    "PersonAvailability",
    "PersonQualification",
    "PlaceOverride",
    "PrivacyNotice",
    "ProofFile",
    "Qualification",
    "QualifyOverride",
    "RegionAdmin",
    "RegistrationCase",
    "ReminderRule",
    "ReqChangeset",
    "ReqChangesetAnswer",
    "ReqDifference",
    "ReqEditor",
    "ReqHall",
    "ReqItem",
    "ReqItemType",
    "ReqLine",
    "ReqNode",
    "ReqNote",
    "ReqOrderStatus",
    "ReqPlacement",
    "ReqShareGroup",
    "ReqShareMember",
    "ReqSnapshot",
    "ReqTeamEstimate",
    "Role",
    "RoleAssignment",
    "RoleRequirement",
    "Screen",
    "ScreenConfig",
    "ScreenGroup",
    "ShortLink",
    "SiteSettings",
    "Stage",
    "StageEntry",
    "StageRound",
    "StandingsTemplate",
    "Team",
    "TeamContact",
    "TeamEvent",
    "TeamEventReferee",
    "TeamEventUser",
    "TeamFollow",
    "TimeWindow",
    "TodoDismissal",
    "Tournament",
    "TournamentMembership",
    "User",
    "UserManager",
    "UserPreference",
    "VisaLetter",
    "VoucherIssue",
    "_leagues_error",
    "default_tiebreak_order",
    "generate_join_code",
    "normalize_discord",
    "normalize_join_code",
    "normalize_phone",
    "tournament_tz",
    "validate_tiebreak_order",
    "validate_timezone",
]

for _model, _path in (
    (PlaceOverride, "stage__league__tournament"),
    (QualifyOverride, "stage__league__tournament"),
    (League, "tournament"),
    (Stage, "league__tournament"),
    (StageEntry, "stage__league__tournament"),
    (StageRound, "stage__league__tournament"),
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
# Saved venue screens, like the other tournament settings. A screen's code is its public link.
audit_register(ScreenConfig, tournament="tournament", m2m_fields={"leagues"})
audit_register(ScreenGroup, tournament="tournament", m2m_fields={"configs"})
# When its TV last loaded the link is no change to the screen.
audit_register(
    Screen,
    tournament="tournament",
    exclude_fields=["last_seen_at"],
    m2m_fields={"configs"},
)
audit_register(HiddenReadyDisplay, tournament="tournament")
# The code is a credential, so it never reaches the log.
audit_register(JoinLink, tournament="tournament", exclude_fields=["code"], m2m_fields={"roles"})
audit_register(Tournament, tournament="self", m2m_fields={"default_roles"})
# Above any tournament: their entries are site-scoped (core.activity.audit.SITE_MODELS). The password
# hash never reaches the log, a login is not a change to the account, and the sidebar's
# sport order is personal UI state.
audit_register_site(User, exclude_fields=["password", "last_login", "nav_sport_order", "language"])
audit_register_site(RegionAdmin)
# A request exists before its tournament does (it is approved into one), so it is site-scoped.
audit_register_site(OrganizerRequest)
# Site admins change the site settings in Django admin; each change is a site entry.
audit_register_site(SiteSettings)

# Bare imports so migration autodetection sees models living in feature modules.
from core.backups.models import BackupRun  # noqa: E402
from core.badges.models import BadgeKind, BadgeLayout, CustomBadge  # noqa: E402
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage  # noqa: E402
from core.ical.models import (  # noqa: E402
    CalendarExportLink,
)
from core.locreq.models import (  # noqa: E402
    ReqChangeset,
    ReqChangesetAnswer,
    ReqDifference,
    ReqEditor,
    ReqHall,
    ReqItem,
    ReqItemType,
    ReqLine,
    ReqNode,
    ReqNote,
    ReqOrderStatus,
    ReqPlacement,
    ReqShareGroup,
    ReqShareMember,
    ReqSnapshot,
    ReqTeamEstimate,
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
from core.people.accommodation_models import (  # noqa: E402
    AccommodationBlock,
    AccommodationRequest,
    ProofFile,
)
from core.people.approval_models import (  # noqa: E402
    ApplicationDecision,
    ApplicationDraft,
    ApprovalGroup,
    ApprovalGroupMember,
    PersonComment,
    UnconfirmedApplication,
)
from core.people.consent import PrivacyNotice  # noqa: E402
from core.people.form_text_models import FormText  # noqa: E402
from core.people.models import (  # noqa: E402
    ApplicationMarker,
    Person,
    PersonAvailability,
    Role,
    RoleAssignment,
)
from core.people.onsite_models import Checkin, CheckinPoint, VoucherIssue  # noqa: E402
from core.people.past_tournaments import PastTournament  # noqa: E402
from core.people.profile import VolunteerProfile  # noqa: E402
from core.people.qualifications import (  # noqa: E402
    PersonQualification,
    Qualification,
    RoleRequirement,
)
from core.people.registration_models import RegistrationCase  # noqa: E402
from core.people.visa_models import VisaLetter  # noqa: E402
from core.shorturl import ShortLink  # noqa: E402
from core.standings_pdf.models import StandingsTemplate  # noqa: E402
from core.team_events.models import (  # noqa: E402
    EventCategory,
    TeamEvent,
    TeamEventReferee,
    TeamEventUser,
)

# The artwork fields hold file names; Activity links them for download (core.artwork_files).
audit_register(StandingsTemplate, tournament="tournament")
audit_register(NotificationSettings, tournament="tournament")
# A short link sits above any tournament, so its entries are site-scoped (user OK 2026-11-07,
# ML-09 b). The click counter changes on every visit and is not a change by a person.
audit_register_site(ShortLink, exclude_fields=["click_count"])
# A backup run sits above any tournament (#769). Only a site admin's "Back up now" writes an
# entry: backup_nightly saves its runs with the audit log off, as the runs are the record.
audit_register_site(BackupRun)
# The list of RoboCup tournaments volunteers choose from; only site admins change it.
audit_register_site(PastTournament)
# Message templates are audited per tournament (user OK 2026-11-07, ML-09 b). The built-in rows
# without a tournament write no entry; W3-M2-fu copies them into every tournament.
audit_register(MailTemplate, tournament="tournament", unscoped_rows=True)
# Venue requirements (#858). A snapshot's and a changeset's JSON are whole lists: the entry
# says one was taken or suggested, the row keeps what it holds. A note's text is not logged.
audit_register(ReqNode, tournament="tournament", m2m_fields={"divisions"})
audit_register(ReqTeamEstimate, tournament="node__tournament")
audit_register(ReqItemType, tournament="tournament")
audit_register(ReqItem, tournament="tournament")
audit_register(ReqLine, tournament="node__tournament")
audit_register(ReqDifference, tournament="node__tournament")
audit_register(ReqEditor, tournament="node__tournament")
audit_register(ReqOrderStatus, tournament="item__tournament")
audit_register(ReqSnapshot, tournament="node__tournament", exclude_fields=["data"])
audit_register(ReqNote, tournament="node__tournament", exclude_fields=["body"])
audit_register(ReqChangeset, tournament="tournament", exclude_fields=["changes"])
audit_register(ReqChangesetAnswer, tournament="changeset__tournament")
audit_register(ReqShareGroup, tournament="item__tournament")
audit_register(ReqShareMember, tournament="group__item__tournament")
audit_register(ReqHall, tournament="tournament")
audit_register(ReqPlacement, tournament="hall__tournament")
# An enquiry: who wrote and their subject are masked, like a volunteer's personal fields; the
# messages' text is never logged. The mailbox's last-run fields are the fetch command's notes,
# not a change anyone made.
audit_register(
    Enquiry,
    tournament="tournament",
    mask_fields=["from_name", "from_email", "subject"],
    mask_callable="core.activity.audit.redact_for_audit",
    mask_label_on_delete=True,  # the label of an e-mail is its subject (#692)
    unscoped_rows=True,  # a question to the site admins has no tournament
    may_join_tournament=True,  # until they hand it to one
)
audit_register(
    EnquiryMessage,
    tournament="enquiry__tournament",
    exclude_fields=["body", "message_id"],
    unscoped_rows=True,  # a question to the site admins has no tournament
    mask_fields=["from_email"],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(
    EnquiryMailbox,
    tournament="tournament",
    exclude_fields=[
        "last_checked_at",
        "last_fetched",
        "last_error",
        "set_aside",
        "set_aside_reason",
    ],
)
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
    m2m_fields={"leagues", "teams", "fields"},
)
# The token is a bearer secret and a poll is not a change: neither reaches the log. Creating,
# rotating (``rotated_at``) and revoking are logged.
audit_register(
    CalendarExportLink, tournament="tournament", exclude_fields=["token", "last_used_at"]
)
audit_register(EventCategory, tournament="tournament")
audit_register(BadgeKind, tournament="tournament")
audit_register(CustomBadge, tournament="tournament")
audit_register(BadgeLayout, tournament="tournament")
# The people of a calendar item: each seat row is the record (created, role changed, removed),
# as ``soccer.MatchReferee`` is a match's referee; the links are not logged on the item.
audit_register(TeamEventReferee, tournament="teamevent__tournament")
audit_register(TeamEventUser, tournament="teamevent__tournament")
audit_register(FieldType, tournament="tournament")
audit_register(Role, tournament="tournament")
audit_register(Qualification, tournament="tournament")
audit_register(RoleRequirement, tournament="role__tournament")
# A person's qualification is personal data, masked like their age.
audit_register(
    PersonQualification,
    tournament="person__tournament",
    mask_fields=["value"],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(RoleAssignment, tournament="person__tournament")
# When a volunteer can help is masked like the rest of their details (#692); its row reads as
# the person's name alone (``PersonAvailability.__str__``).
audit_register(
    PersonAvailability,
    tournament="person__tournament",
    mask_fields=["starts_at", "ends_at"],
    mask_callable="core.activity.audit.redact_for_audit",
)
# A decision's warnings quote the person's values (an age, a level), masked like the values.
audit_register(
    ApplicationDecision,
    tournament="person__tournament",
    exclude_fields=["skip_note"],
    mask_fields=["warnings"],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(PersonComment, tournament="person__tournament", exclude_fields=["body"])
audit_register(ApprovalGroup, tournament="tournament")
audit_register(FormText, tournament="tournament")
audit_register(ApprovalGroupMember, tournament="group__tournament")
audit_register(ApplicationDraft, tournament="tournament", exclude_fields=["data"])
# Site-scoped although it has a tournament: organizers must not see one before it is confirmed.
audit_register_site(
    UnconfirmedApplication,
    exclude_fields=["data", "token_hash"],
    mask_fields=["email"],
    mask_callable="core.activity.audit.redact_for_audit",
)
# A privacy notice text: each saved text is one row. The site's rows (no tournament) write no
# tournament entry, like the built-in message templates.
audit_register(PrivacyNotice, tournament="tournament", unscoped_rows=True)
# On site: the site's default check-in points write no tournament entry; a check-in and a food
# voucher are tournament records of the person (who checked them in, when).
audit_register(CheckinPoint, tournament="tournament", unscoped_rows=True)
audit_register(Checkin, tournament="person__tournament")
audit_register(VoucherIssue, tournament="person__tournament")
# Cvent system registration: a tournament record of the person (who sent and registered them).
# Whether Cvent heard that they asked for a visa letter is masked, as their answer is.
audit_register(
    RegistrationCase,
    tournament="person__tournament",
    mask_fields=["letter_passed_on"],
    mask_callable="core.activity.audit.redact_for_audit",
)
# Accommodation: a block is tournament setup. A request and its proof of travel are personal,
# masked like a volunteer's other details: the entry says who decided and which nights were
# asked and confirmed (the beds are counted by night), never the notes or the ticket.
audit_register(AccommodationBlock, tournament="tournament")
audit_register(
    AccommodationRequest,
    tournament="person__tournament",
    mask_fields=[
        "note",
        "proof_link",
        "proof_note",
        "decision_note",
        "change_note",
    ],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(
    ProofFile,
    tournament="request__person__tournament",
    mask_fields=["file", "original_name"],
    mask_callable="core.activity.audit.redact_for_audit",
)
audit_register(
    VisaLetter,
    tournament="tournament",
    mask_fields=["file", "original_name"],
    mask_callable="core.activity.audit.redact_for_audit",
)
# The marker of a deleted application: its contact address and reason are masked like a
# person's.
audit_register(
    ApplicationMarker,
    tournament="tournament",
    mask_fields=["email", "reason"],
    mask_callable="core.activity.audit.redact_for_audit",
)
# A volunteer's profile belongs to their account, so its entries have no tournament.
audit_register_site(
    VolunteerProfile,
    mask_fields=[
        "gender",
        "region",
        "age",
        "english_proficiency",
        "languages",
        "past_tournaments",
        "tshirt_size",
    ],
    mask_callable="core.activity.audit.redact_for_audit",
)
# A person's personal data (contact address, gender, region, age, country, English level, languages,
# T-shirt size, dietary requirements, other limitations, the ID in the source system, the past tournaments they
# have been to) and what they wrote (notes, preferences, wishes, application note, the referee
# card's answers and the copies the deciders last decided on) is masked like a referee's notes:
# the trail says it was set, changed or cleared, never what it says (#692). So the log keeps
# none of what archiving blanks (``core.people.retention``); the name stays readable.
audit_register(
    Person,
    tournament="tournament",
    mask_fields=[
        "email",
        "tshirt_size",
        "preferred_roles",
        "past_tournaments",
        "gender",
        "age",
        "country",
        "region",
        "english_proficiency",
        "notes",
        "preferences",
        "external_id",
        "languages",
        "application_note",
        "referee_answers",
        "referee_answers_decided",
        "application_decided",
        "retraction_reason",
        "dietary",
        "dietary_note",
        "other_limitations",
        "symposium_attending",
        "availability_note",
        "travelling_with_team",
        "team_name",
        "visa_letter",
        "staying_with_team",
        "arrival_at",
        "departure_at",
        "arrival_unknown",
        "departure_unknown",
    ],
    mask_callable="core.activity.audit.redact_for_audit",
)
