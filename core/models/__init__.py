"""Core models. Submodules group the tables by concern; import from here.

This package also imports the models that live in core's domain packages, so
``from core.models import X`` works for every ``core`` model, and registers them all
for the audit log.
"""

from core.activity.audit import audit_register, audit_register_site, audit_scope
from core.activity.tags import ACCESS, GAMEPLAY, Tags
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
from core.models.site import ShortLink, SiteSettings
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

audit_register(
    PlaceOverride,
    QualifyOverride,
    StageRound,
    tournament="stage__league__tournament",
    tags=Tags(GAMEPLAY),
)
audit_register(StageEntry, tournament="stage__league__tournament")
audit_register(Stage, Team, tournament="league__tournament")
audit_register(League, TodoDismissal, ContactKind, HiddenReadyDisplay)
audit_register(TournamentMembership, tags=Tags(ACCESS))
# A contact's Discord handle and phone are masked: the trail says they were set, changed or
# cleared, never what they were. The email stays readable, for tracing.
audit_register(TeamContact, tournament="team__league__tournament", mask=["discord_handle", "phone"])
audit_register(Field, m2m=["leagues"], tags=Tags(leagues=("leagues__id",)))
# Saved venue screens, like the other tournament settings. A screen's code is its public link.
audit_register(ScreenConfig, m2m=["leagues"])
audit_register(ScreenGroup, Screen, m2m=["configs"])
# The code is a credential, so it never reaches the log.
audit_register(JoinLink, exclude=["code"], m2m=["roles"], tags=Tags(ACCESS))
audit_register(Tournament, tournament="self", m2m=["default_roles"])
# Above any tournament: their entries are site-scoped (core.activity.audit.SITE_MODELS). The password
# hash never reaches the log, a login is not a change to the account, and the sidebar's
# sport order is personal UI state.
audit_register_site(User, exclude=["password", "last_login", "nav_sport_order"])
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
)
from core.people.consent import PrivacyNotice  # noqa: E402
from core.people.models import (  # noqa: E402
    ApplicationMarker,
    Person,
    PersonAvailability,
    Role,
    RoleAssignment,
    VolunteerEvent,
)
from core.people.onsite_models import Checkin, CheckinPoint, VoucherIssue  # noqa: E402
from core.people.qualifications import (  # noqa: E402
    PersonQualification,
    Qualification,
    RoleRequirement,
)
from core.people.registration_models import RegistrationCase  # noqa: E402
from core.standings_pdf.models import StandingsTemplate  # noqa: E402
from core.team_events.models import (  # noqa: E402
    EventCategory,
    TeamEvent,
    TeamEventReferee,
    TeamEventUser,
)

# The artwork fields of StandingsTemplate hold file names; Activity links them for download
# (core.artwork_files). A block of beds is tournament setup, unlike the requests for one.
audit_register(
    StandingsTemplate,
    NotificationSettings,
    Mailing,
    ReminderRule,
    EventCategory,
    BadgeKind,
    CustomBadge,
    BadgeLayout,
    FieldType,
    Role,
    Qualification,
    VolunteerEvent,
    AccommodationBlock,
)
# A short link sits above any tournament, so its entries are site-scoped. The click counter
# changes on every visit and is not a change by a person.
audit_register_site(ShortLink, exclude=["click_count"])
# A backup run sits above any tournament. Only a site admin's "Back up now" writes an
# entry: backup_nightly saves its runs with the audit log off, as the runs are the record.
audit_register_site(BackupRun)
# Tournament rows are audited; the site's own rows (no tournament) write no entry: the built-in
# message templates, the site's privacy notice texts and the default check-in points.
audit_register(MailTemplate, PrivacyNotice, CheckinPoint, unscoped_rows=True)
# An enquiry: who wrote and their subject are masked, like a volunteer's personal fields; the
# messages' text is never logged. The mailbox's last-run fields are the fetch command's notes,
# not a change anyone made.
audit_register(
    Enquiry,
    mask=["from_name", "from_email", "subject"],
    mask_label_on_delete=True,  # the label is the subject
)
audit_register(
    EnquiryMessage,
    tournament="enquiry__tournament",
    exclude=["body", "message_id"],
    mask=["from_email"],
)
audit_register(
    EnquiryMailbox,
    exclude=["last_checked_at", "last_fetched", "last_error", "set_aside", "set_aside_reason"],
)
# A visitor following a team: the address is masked, like a volunteer's personal fields; the
# manage token is a bearer secret and ``events`` is the follow's own trail. Its entries, like a
# mail's, name the team but not the league.
audit_register(TeamFollow, exclude=["token", "events"], mask=["email"], tags=Tags(leagues=()))
# The send log is its own record: no automatic entries for every status change, but the
# host's "Send now" / "Don't send" on Outgoing mails writes an entry by hand (``log_change``).
audit_scope(OutboundEmail, tags=Tags(leagues=()))
# Contact and mentor emails stay readable in the log, so "why wasn't I notified" can be traced.
audit_register(NotificationOptIn, exclude=["manage_token"])
audit_register(
    TeamEvent,
    m2m=["leagues", "teams", "fields"],
    tags=Tags(
        leagues=("leagues__id",),
        teams=("teams__id",),
        referees=("staff_referees__id",),
        fields=("fields__id",),
    ),
)
# The token is a bearer secret and a poll is not a change: neither reaches the log. Creating,
# rotating (``rotated_at``) and revoking are logged.
audit_register(CalendarExportLink, exclude=["token", "last_used_at"], tags=Tags(referees=()))
# The people of a calendar item: each seat row is the record (created, role changed, removed),
# as ``soccer.MatchReferee`` is a match's referee; the links are not logged on the item.
audit_register(
    TeamEventReferee,
    TeamEventUser,
    tournament="teamevent__tournament",
    tags=Tags(leagues=("teamevent__leagues__id",)),
)
audit_register(
    RoleRequirement, tournament="role__tournament", tags=Tags(leagues=("role__league_id",))
)
# Who may do what: the role a person holds may carry permissions.
audit_register(RoleAssignment, tournament="person__tournament", tags=Tags(ACCESS))
audit_register(ApprovalGroup, tags=Tags(ACCESS))
audit_register(ApprovalGroupMember, tournament="group__tournament", tags=Tags(ACCESS))
# A person's qualification is personal data, masked like their age.
audit_register(PersonQualification, tournament="person__tournament", mask=["value"])
# What is about a person who also referees shows under that referee.
_PERSONS_REFEREE = Tags(referees=("person__referee__pk",))
# When a volunteer can help is masked like the rest of their details; its row reads as
# the person's name alone (``PersonAvailability.__str__``).
audit_register(
    PersonAvailability,
    tournament="person__tournament",
    mask=["starts_at", "ends_at"],
    tags=_PERSONS_REFEREE,
)
# A decision's warnings quote the person's values (an age, a level), masked like the values.
audit_register(
    ApplicationDecision, tournament="person__tournament", exclude=["skip_note"], mask=["warnings"]
)
audit_register(PersonComment, tournament="person__tournament", exclude=["body"])
audit_register(ApplicationDraft, exclude=["data"])
# A check-in, a food voucher and a Cvent registration are tournament records of the person
# (who checked them in, sent or registered them, and when).
audit_register(Checkin, RegistrationCase, tournament="person__tournament", tags=_PERSONS_REFEREE)
audit_register(VoucherIssue, tournament="person__tournament")
# An accommodation request and its proof of travel are personal, masked like a volunteer's
# other details: the entry says who decided and which nights were asked and confirmed (the
# beds are counted by night), never the notes, times or ticket.
audit_register(
    AccommodationRequest,
    tournament="person__tournament",
    mask=[
        "note",
        "arrival_at",
        "departure_at",
        "proof_link",
        "proof_note",
        "decision_note",
        "change_note",
    ],
    tags=_PERSONS_REFEREE,
)
audit_register(
    ProofFile,
    tournament="request__person__tournament",
    mask=["file", "original_name"],
    tags=Tags(referees=("request__person__referee__pk",)),
)
# The marker of a deleted application: its contact address and reason are masked like a
# person's.
audit_register(ApplicationMarker, mask=["email", "reason"])
# A person's personal data (contact address, gender, age, country, English level, languages,
# T-shirt size, dietary requirements, the ID in the source system, the past tournaments they
# worked at) and what they wrote (notes, preferences, wishes, application note, the referee
# card's answers and the copies the deciders last decided on) is masked like a referee's notes:
# the trail says it was set, changed or cleared, never what it says. So the log keeps
# none of what archiving blanks (``core.people.retention``); the name stays readable.
audit_register(
    Person,
    m2m=["experience"],
    mask=[
        "email",
        "tshirt_size",
        "preferred_roles",
        "experience",
        "gender",
        "age",
        "country",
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
        "symposium_attending",
    ],
)
