"""Write-time tags on tournament audit entries (#399, D-ACT-2).

Every tournament entry gets, next to its ``tournament_id``:

- ``involves``: the leagues, teams, referees and fields it is about, and its match (id and
  code), read from the object when the entry is written;
- ``category``: gameplay, setup or access;
- ``event``: a named event when the rules below recognise one (``result_entered``...);
- ``source``: where the write came from (web, referee app, import, command line...);
- ``tag_v``: the version of these rules. A backfill re-tags entries below ``TAG_VERSION``.

The Activity page filters on these keys, so entries about deleted objects still filter.

``TAGS`` declares, per audit-scoped model, the paths from a row to the ids it involves. A
path is Django-style (``stage__league_id``); a hop through a reverse or many-to-many relation
(``match_referees__referee_id``) yields a list. ``involvement`` is a pure function of the
values found at those paths, and ``classify`` and ``source_of`` are pure functions of an
entry's own data, so a backfill can feed them recorded values instead of live rows.

Kept free of ``core.activity.audit`` imports: ``core.activity.audit`` stamps the tags.
"""

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Manager, Model, prefetch_related_objects
from django.utils.module_loading import import_string

#: Bump when a rule below changes; older entries are then re-tagged by the backfill.
TAG_VERSION = 2

GAMEPLAY, SETUP, ACCESS = "gameplay", "setup", "access"
#: What happens during a match without changing its score. The Activity page leaves it out
#: unless it is ticked (user, 2026-12-29).
GAME_STATE = "game_state"
CATEGORIES = (GAMEPLAY, SETUP, ACCESS, GAME_STATE)
#: The context of an action, for the models whose category depends on it (``Tags.contextual``).
CONTEXTS = (GAMEPLAY, SETUP)

#: Where a write came from. A marker may name one; otherwise ``source_of`` derives it.
#: ``portal`` is reserved for writes made through a team or volunteer portal link; nothing
#: sets it yet.
SOURCES = ("web", "referee_app", "import", "cli", "portal", "system", "ical")

#: Named events. A marker may name one (``match_reopen`` does); otherwise ``classify``
#: derives it from the entry's changes.
EVENTS = (
    "result_entered",
    "result_corrected",
    "match_reopen",
    "rescheduled",
    "cancelled",
    "forfeited",
    "referee_assigned",
    "referee_removed",
    "archived",
    "unarchived",
    "host_added",
    "host_removed",
    "role_granted",
    "role_revoked",
    "link_issued",
    "link_revoked",
    "game_state",
)
#: Events that make an entry an access entry, whatever its model's category.
ACCESS_EVENTS = frozenset(
    {
        "archived",
        "unarchived",
        "host_added",
        "host_removed",
        "role_granted",
        "role_revoked",
        "link_issued",
        "link_revoked",
    }
)

#: The keys of ``involves``. Id lists are sorted and never empty; an empty one is left out.
ID_KEYS = ("league_ids", "team_ids", "referee_ids", "field_ids")
MATCH_ID, MATCH_CODE = "match_id", "match_code"
#: Events that are result lines; they carry their submitter.
RESULT_EVENTS = frozenset({"result_entered", "result_corrected"})

# auditlog's ``LogEntry.Action`` values, repeated so this module stays import-light.
CREATE, UPDATE, DELETE = 0, 1, 2


@dataclass(frozen=True)
class Tags:
    """How one model's entries are tagged.

    Each id field lists paths from the row to ids of that kind. ``on_update`` names paths
    read only for update entries (they cost a query; a fresh row has nothing there yet and a
    deleted one logs its own children). ``links`` maps a logged many-to-many field to the id
    key its added or removed members join (a field's removed league is still involved).
    ``none`` says why a model involves nothing; it is required when no path is declared.

    Context (#399, 2026-10-29): ``contextual`` models take their category from the entry's
    ``context`` marker (``gameplay`` or ``setup``) when it has one, else ``category``.
    ``write_context`` names a function (``module.path:name``) that derives ``context`` and
    ``context_match`` (the match an action happened during) from the row at write time; an
    explicit ``audit_context`` marker wins over it. ``replaced`` maps a foreign key whose OLD
    value stays involved ("robot" -> the robot a module was taken from) to the model it
    points at and the id keys to read there, so a detach still shows for the old team.
    """

    category: str
    leagues: tuple[str, ...] = ()
    teams: tuple[str, ...] = ()
    referees: tuple[str, ...] = ()
    fields: tuple[str, ...] = ()
    match: str | None = None
    match_code: str | None = None
    on_update: frozenset[str] = frozenset()
    links: Mapping[str, str] = field(default_factory=dict)
    none: str = ""
    contextual: bool = False
    write_context: str | None = None
    replaced: Mapping[str, tuple[str, Mapping[str, str]]] = field(default_factory=dict)

    def __post_init__(self):
        if self.category not in CATEGORIES:
            raise ValueError(f"unknown category {self.category!r}")
        if not self.paths(UPDATE) and not self.none.strip():
            raise ValueError("a model that involves nothing must say why (none=...)")
        if self.paths(UPDATE) and self.none:
            raise ValueError("none= is for models that declare no path")
        if not self.on_update <= set(self.paths(UPDATE)):
            raise ValueError("on_update names a path the model does not declare")

    def by_key(self) -> dict[str, tuple[str, ...]]:
        return {
            "league_ids": self.leagues,
            "team_ids": self.teams,
            "referee_ids": self.referees,
            "field_ids": self.fields,
        }

    def paths(self, action: int) -> list[str]:
        """Every path ``involvement`` reads for an entry of ``action``, in a stable order."""
        found = [p for paths in self.by_key().values() for p in paths]
        found += [p for p in (self.match, self.match_code) if p]
        if action != UPDATE:
            found = [p for p in found if p not in self.on_update]
        return list(dict.fromkeys(found))


def _none(category: str, reason: str) -> Tags:
    return Tags(category, none=reason)


_MATCH = {
    "leagues": ("match__stage__league_id",),
    "teams": ("match__home_team_id", "match__away_team_id"),
    "match": "match_id",
    "match_code": "match__code",
}

#: Model label -> its tags. ``core.tests.test_activity_tags`` requires one per scoped model.
TAGS: dict[str, Tags] = {
    # Tournament setup; its archive and unarchive entries are access (``classify``).
    "core.Tournament": _none(SETUP, "the tournament itself, not one league of it"),
    "core.StandingsTemplate": _none(SETUP, "one standings sheet serves the whole tournament"),
    "core.FieldType": _none(SETUP, "field type definitions apply tournament-wide"),
    "core.League": Tags(SETUP, leagues=("pk",)),
    "core.Stage": Tags(SETUP, leagues=("league_id",)),
    "core.StageRound": Tags(GAMEPLAY, leagues=("stage__league_id",)),
    "core.PlaceOverride": Tags(GAMEPLAY, leagues=("stage__league_id",), teams=("team_id",)),
    "core.QualifyOverride": Tags(GAMEPLAY, leagues=("stage__league_id",), teams=("team_id",)),
    "core.StageEntry": Tags(SETUP, leagues=("stage__league_id",), teams=("team_id",)),
    "core.Team": Tags(SETUP, leagues=("league_id",), teams=("pk",)),
    "core.TeamContact": Tags(SETUP, leagues=("team__league_id",), teams=("team_id",)),
    # Rotating or revoking a team link concerns that team; the whole-event link has neither.
    "core.CalendarExportLink": Tags(SETUP, leagues=("league_id",), teams=("team_id",)),
    "core.Field": Tags(
        SETUP,
        leagues=("leagues__id",),
        fields=("pk",),
        on_update=frozenset({"leagues__id"}),
        links={"leagues": "league_ids"},
    ),
    "core.JoinLink": _none(ACCESS, "a join link is tournament-wide"),
    "core.NotificationOptIn": _none(SETUP, "consent is keyed by address, not by team"),
    "core.OutboundEmail": Tags(SETUP, teams=("team_id",)),
    "core.Mailing": _none(SETUP, "a composed send is about its recipients' rule, not one team"),
    "core.MailTemplate": _none(SETUP, "a message text is kept for the tournament, not one league"),
    "core.TeamFollow": Tags(SETUP, teams=("team_id",)),
    "core.NotificationSettings": _none(SETUP, "notification switches are tournament-wide"),
    # Planning rows (#435). Their links are set after the insert, so a new event names its
    # leagues, teams and fields through the link entries, as a field does; its staff through
    # their own seat rows (core.TeamEventReferee / TeamEventUser).
    "core.TeamEvent": Tags(
        SETUP,
        leagues=("leagues__id",),
        teams=("teams__id",),
        referees=("staff_referees__id",),
        fields=("fields__id",),
        on_update=frozenset({"leagues__id", "teams__id", "staff_referees__id", "fields__id"}),
        links={
            "leagues": "league_ids",
            "teams": "team_ids",
            "fields": "field_ids",
        },
    ),
    # A rule is tournament-wide, or narrowed to a league or a team (both null when wider).
    "core.ReminderRule": Tags(SETUP, leagues=("league_id",), teams=("team_id",)),
    "core.ContactKind": _none(SETUP, "a kind of team contact is tournament-wide"),
    "core.BadgeKind": _none(SETUP, "a kind of badge is tournament-wide"),
    "core.CustomBadge": _none(SETUP, "a badge for someone without a role is tournament-wide"),
    "core.BadgeLayout": _none(SETUP, "the badge size is tournament-wide"),
    "core.EventCategory": _none(SETUP, "a category of calendar items is tournament-wide"),
    # A person's seat on a calendar item (created, role changed, removed): the record of who
    # runs it, as a match referee row is for a match.
    "core.TeamEventReferee": Tags(
        SETUP, leagues=("teamevent__leagues__id",), referees=("referee_id",)
    ),
    "core.TeamEventUser": Tags(SETUP, leagues=("teamevent__leagues__id",)),
    "core.TournamentMembership": _none(ACCESS, "an organizer of the whole tournament"),
    "core.Person": _none(SETUP, "people are tournament-wide"),
    "core.ApplicationMarker": _none(SETUP, "what stays of a deleted application"),
    "core.CheckinPoint": _none(
        SETUP, "a check-in point is tournament-wide, or one of the site's defaults"
    ),
    "core.Checkin": Tags(SETUP, referees=("person__referee__pk",)),
    "core.VoucherIssue": _none(SETUP, "a food voucher is for the whole tournament"),
    "core.RegistrationCase": Tags(SETUP, referees=("person__referee__pk",)),
    "core.AccommodationBlock": _none(SETUP, "a block of beds is tournament-wide"),
    "core.AccommodationRequest": Tags(SETUP, referees=("person__referee__pk",)),
    "core.ProofFile": Tags(SETUP, referees=("request__person__referee__pk",)),
    "core.VisaLetter": Tags(SETUP, referees=("person__referee__pk",)),
    "core.Role": Tags(SETUP, leagues=("league_id",)),  # league is null for a tournament-wide role
    "core.Qualification": _none(SETUP, "a qualification is tournament-wide"),
    "core.PersonQualification": _none(SETUP, "people are tournament-wide"),
    "core.RoleRequirement": Tags(SETUP, leagues=("role__league_id",)),
    "core.PersonAvailability": Tags(SETUP, referees=("person__referee__pk",)),
    "core.RoleAssignment": _none(ACCESS, "a role a person holds; its role may carry permissions"),
    "core.ApplicationDecision": _none(SETUP, "a decision on one application"),
    "core.PersonComment": _none(SETUP, "a comment on one application"),
    "core.ApplicationDraft": _none(SETUP, "a partly filled application"),
    "core.ApprovalGroup": _none(ACCESS, "an approver or junior execs group is tournament-wide"),
    "core.ApprovalGroupMember": _none(ACCESS, "a member of an approver or junior execs group"),
    "core.FormText": _none(SETUP, "a text of the volunteer form is for the whole tournament"),
    "core.PrivacyNotice": _none(SETUP, "a privacy notice text is for the whole tournament"),
    "core.Enquiry": _none(SETUP, "a question to the tournament"),
    "core.EnquiryMessage": _none(SETUP, "a message of one enquiry"),
    "core.EnquiryMailbox": _none(SETUP, "the mailbox the tournament reads for enquiries"),
    **{
        f"core.{name}": _none(SETUP, "venue requirements; their leagues are not Scoreboard leagues")
        for name in (
            "ReqNode",
            "ReqTeamEstimate",
            "ReqItemType",
            "ReqItem",
            "ReqLine",
            "ReqDifference",
            "ReqOrderStatus",
            "ReqSnapshot",
            "ReqNote",
            "ReqChangeset",
            "ReqChangesetAnswer",
            "ReqShareGroup",
            "ReqShareMember",
            "ReqHall",
            "ReqPlacement",
        )
    },
    "core.ReqEditor": _none(ACCESS, "an editor of the venue requirements: write rights and a link"),
    "core.TodoDismissal": _none(SETUP, "the to-do list is shared by the whole tournament"),
    "core.Screen": _none(SETUP, "a TV at the venue; its displays may show any league"),
    "core.ScreenGroup": _none(SETUP, "a TV group: TVs that show the same pages, tournament-wide"),
    "core.ScreenConfig": _none(SETUP, "a display, usually across several leagues"),
    "core.HiddenReadyDisplay": _none(
        SETUP, "a ready-made display taken off the public page; room doors span every league"
    ),
    "soccer.Match": Tags(
        GAMEPLAY,
        leagues=("stage__league_id",),
        teams=("home_team_id", "away_team_id"),
        # Q3 of the plan: a result or reschedule involves the referees assigned then.
        referees=("match_referees__referee_id",),
        fields=("field_id",),
        match="pk",
        match_code="code",
        on_update=frozenset({"match_referees__referee_id"}),
    ),
    "soccer.MatchNoteReview": Tags(GAMEPLAY, **_MATCH),
    "soccer.MatchReferee": Tags(
        GAMEPLAY,
        **_MATCH,
        referees=("referee_id",),
        fields=("match__field_id",),
    ),
    "soccer.MatchCapabilityToken": Tags(ACCESS, **_MATCH),
    "soccer.LiveEvent": Tags(GAMEPLAY, **_MATCH),
    "soccer.ScheduleTemplate": _none(SETUP, "tournament-wide schedule defaults"),
    "soccer.LeagueScheduleOverrides": Tags(SETUP, leagues=("league_id",)),
    "inspection.LeagueInspection": Tags(SETUP, leagues=("league_id",)),
    "soccer.SoccerStageConfig": Tags(SETUP, leagues=("stage__league_id",)),
    "soccer.FieldAvailability": Tags(SETUP, leagues=("field__leagues__id",), fields=("field_id",)),
    "soccer.FieldHoursDay": Tags(SETUP, leagues=("field__leagues__id",), fields=("field_id",)),
    "soccer.Referee": Tags(SETUP, referees=("pk",)),
    "soccer.RefereePlanSettings": _none(SETUP, "planner weights are tournament-wide"),
    "soccer.RefereeLeagueEligibility": Tags(
        SETUP, leagues=("league_id",), referees=("referee_id",)
    ),
    "soccer.RefereeTeamConflict": Tags(
        SETUP, leagues=("team__league_id",), teams=("team_id",), referees=("referee_id",)
    ),
    # Context decides the category (#399, 2026-10-29). A robot is setup unless a marker says
    # the write came from a game (the referee app or API); an inspection is gameplay on a
    # tournament day or for a match, else setup. Teams and the match always stay on the line,
    # so filtering for either shows it whatever its category.
    "inspection.Robot": Tags(
        SETUP, leagues=("team__league_id",), teams=("team_id",), contextual=True
    ),
    "inspection.Photo": Tags(
        SETUP,
        leagues=("robot__team__league_id", "team__league_id"),
        teams=("robot__team_id", "team_id"),
        contextual=True,
        write_context="inspection.activity_context:photo_context",
    ),
    "inspection.Inspection": Tags(
        GAMEPLAY,
        leagues=("robot__team__league_id",),
        teams=("robot__team_id",),
        contextual=True,
        write_context="inspection.activity_context:inspection_context",
    ),
    "inspection.InspectionResult": Tags(
        GAMEPLAY,
        leagues=("inspection__robot__team__league_id",),
        teams=("inspection__robot__team_id",),
        contextual=True,
        write_context="inspection.activity_context:result_context",
    ),
    # A module is setup, but one assigned or replaced during a game also involves the match.
    "soccer.Module": Tags(
        SETUP,
        leagues=("robot__team__league_id",),
        teams=("robot__team_id",),
        write_context="soccer.activity_context:module_context",
        replaced={
            "robot": ("inspection.Robot", {"team_ids": "team_id", "league_ids": "team__league_id"})
        },
    ),
    "inspection.InspectionCondition": Tags(
        GAMEPLAY,
        leagues=("inspection__robot__team__league_id",),
        teams=("inspection__robot__team_id",),
        contextual=True,
        write_context="inspection.activity_context:condition_context",
    ),
    "inspection.InspectionPoint": Tags(SETUP, leagues=("league_id",)),
    "inspection.ChecklistTemplate": _none(
        SETUP, "a checklist is shared by the leagues that pick it, or by the site library"
    ),
    "inspection.ChecklistItem": _none(SETUP, "an item of a shared checklist"),
    "inspection.ChecklistVersion": _none(SETUP, "a recorded snapshot of a checklist"),
    "rescue.RescueRound": Tags(SETUP, leagues=("stage__league_id",)),
    "rescue.RescueRuleSet": _none(SETUP, "a rule set is shared by the stages that score with it"),
    "rescue.RescueRuleSetVersion": _none(SETUP, "a frozen snapshot of a rule set"),
    "rescue.RescueElementType": Tags(SETUP, leagues=("stage__league_id",)),
    "rescue.RescueStageRules": Tags(SETUP, leagues=("stage__league_id",)),
    "rescue.RescueTileDesign": Tags(SETUP, leagues=("stage__league_id",)),
    "rescue.RescueMap": Tags(SETUP, leagues=("stage__league_id",)),
    "rescue.RescueRunCounter": Tags(GAMEPLAY, leagues=("stage__league_id",)),
    "rescue.RescueRun": Tags(GAMEPLAY, leagues=("stage__league_id",), teams=("team_id",)),
    "rescue.RunPerson": Tags(
        GAMEPLAY,
        leagues=("run__stage__league_id",),
        teams=("run__team_id",),
        fields=("run__field_id",),
    ),
    "rescue.RunNoteReview": Tags(
        GAMEPLAY,
        leagues=("run__stage__league_id",),
        teams=("team_id",),
        fields=("run__field_id",),
    ),
    "rescue.RescuePublishing": Tags(SETUP, leagues=("league_id",)),
    "rescue.RescuePublishedRound": Tags(SETUP, leagues=("stage__league_id",)),
    "rescue.RescueOverallOverride": Tags(GAMEPLAY, leagues=("league_id",), teams=("team_id",)),
    "soccer.AwardScore": Tags(SETUP, leagues=("team__league_id",), teams=("team_id",)),
    "documents.Document": Tags(SETUP, leagues=("league_id",)),
    "documents.Submission": Tags(SETUP, leagues=("team__league_id",), teams=("team_id",)),
    "documents.SubmissionFile": Tags(
        SETUP, leagues=("submission__team__league_id",), teams=("submission__team_id",)
    ),
    "documents.Reviewer": Tags(ACCESS, leagues=("league_id",)),
    "documents.Review": Tags(
        SETUP, leagues=("submission__team__league_id",), teams=("submission__team_id",)
    ),
    "documents.ReviewBlock": Tags(SETUP, leagues=("document__league_id",)),
    "documents.ReviewQuestion": Tags(SETUP, leagues=("review_block__document__league_id",)),
    "documents.ReviewOffer": Tags(SETUP, leagues=("document__league_id",)),
    "documents.ReviewAssignment": Tags(
        ACCESS, leagues=("review_block__document__league_id",), teams=("team_id",)
    ),
    "documents.CabinetFile": Tags(SETUP, leagues=("league_id",), teams=("team_id",)),
    "documents.DocumentSettings": _none(SETUP, "a tournament-wide setting"),
    "documents.RankingSettings": Tags(SETUP, leagues=("league_id",)),
    "documents.DocumentType": _none(
        SETUP, "a template is offered to every league of its audience, or is the site library"
    ),
    "documents.ScoringGraph": _none(
        SETUP, "a graph is shared by the documents, interviews and leagues that score with it"
    ),
    "interviews.InterviewTemplate": _none(
        SETUP, "a template is offered to every league of its sport, or is the site library"
    ),
    "interviews.Interview": Tags(SETUP, leagues=("league_id",)),
    "interviews.InterviewBlock": Tags(SETUP, leagues=("interview__league_id",)),
    "interviews.InterviewQuestion": Tags(SETUP, leagues=("review_block__interview__league_id",)),
    "interviews.InterviewAssignment": Tags(
        ACCESS, leagues=("interview__league_id",), teams=("team_id",)
    ),
    "interviews.InterviewScore": Tags(SETUP, leagues=("interview__league_id",), teams=("team_id",)),
}


def tags_for(model: type[Model]) -> Tags | None:
    return TAGS.get(model._meta.label)


# --- Reading values from a live row (write time) ---------------------------------------


def read_path(obj: Model, path: str) -> Any:
    """The value at ``path`` from ``obj``, following the relations the row has cached.

    A hop through a related manager returns a list: from a prefetch when there is one, else
    from one ``values_list`` query. A hop to a row that no longer exists reads as ``None``.
    """
    head, _, rest = path.partition("__")
    try:
        target = getattr(obj, head)
    except ObjectDoesNotExist:
        return None
    if not rest or target is None:
        return target
    if isinstance(target, Manager):
        if _prefetched(obj, head):
            return [value for row in target.all() for value in _flat(read_path(row, rest))]
        if obj.pk is None:
            return []
        return list(target.values_list(rest, flat=True))
    return read_path(target, rest)


def involves_of(obj: Model, action: int) -> dict | None:
    """``obj``'s ``involves`` for an entry of ``action``; ``None`` for an untagged model."""
    tags = tags_for(type(obj))
    if tags is None:
        return None
    return involvement(tags, {path: read_path(obj, path) for path in tags.paths(action)})


@contextmanager
def prefetched_tags(objs: list[Model], action: int):
    """For a batch of rows of one model, prefetch the related lists their tags read for
    ``action`` (one query, not one per row), and drop those caches again afterwards: a
    caller's later ``match.match_referees.all()`` must not read a stale list."""
    models = {type(obj) for obj in objs}
    tags = tags_for(next(iter(models))) if len(objs) > 1 and len(models) == 1 else None
    names = []
    if tags is not None:
        relations = {f.name: f for f in type(objs[0])._meta.get_fields()}
        for head in dict.fromkeys(path.split("__")[0] for path in tags.paths(action)):
            relation = relations.get(head)  # None for "pk" or an attname ("league_id")
            many = relation is not None and (relation.one_to_many or relation.many_to_many)
            if many and not all(_prefetched(obj, head) for obj in objs):
                names.append(head)
    # Only the rows this call prefetches for are cleaned up again: a caller's own prefetch
    # on some rows stays.
    fresh = [(obj, name) for name in names for obj in objs if not _prefetched(obj, name)]
    if names:
        prefetch_related_objects(objs, *names)
    try:
        yield
    finally:
        for obj, name in fresh:
            obj._prefetched_objects_cache.pop(name, None)


def _prefetched(obj: Model, name: str) -> bool:
    return name in getattr(obj, "_prefetched_objects_cache", {})


def link_involves(obj: Model, field_name: str, pks: Iterable, involves: dict) -> dict:
    """``involves`` for a many-to-many entry on ``obj.<field_name>`` changing ``pks``."""
    tags = tags_for(type(obj))
    key = tags.links.get(field_name) if tags else None
    if key is None:
        return involves
    ids = sorted(set(involves.get(key, [])) | set(_ids(pks)))
    return {**involves, key: ids} if ids else involves


# --- Pure rules (shared with the backfill) ---------------------------------------------


def _flat(value) -> list:
    if value is None:
        return []
    if isinstance(value, list | tuple | set | frozenset):
        return list(value)
    return [value]


def _ids(values: Iterable) -> list[int]:
    found = set()
    for value in values:
        try:
            number = int(value)
        except TypeError, ValueError:
            continue  # None, "None" or "" as auditlog records an unset key
        if number > 0:
            found.add(number)
    return sorted(found)


def involvement(tags: Tags, values: Mapping[str, Any]) -> dict:
    """``involves`` from ``values`` (path -> value or list of values) for a ``tags`` model.

    Ids may come as ints or as auditlog's strings; unset ones are skipped.
    """
    out: dict[str, Any] = {}
    for key, paths in tags.by_key().items():
        if ids := _ids(v for path in paths for v in _flat(values.get(path))):
            out[key] = ids
    if tags.match and (match_ids := _ids(_flat(values.get(tags.match)))):
        out[MATCH_ID] = match_ids[0]
    if tags.match_code:
        code = values.get(tags.match_code)
        if code not in (None, "", "None"):
            out[MATCH_CODE] = str(code)
    return out


# Match statuses, as ``soccer.models.Match.Status`` stores them (checked by a test).
SCHEDULED, COMPLETED, CANCELLED = "scheduled", "completed", "cancelled"
FORFEIT_STATUSES = frozenset({"forfeited", "withdrawn_forfeit"})
REPORTED_STATUSES = frozenset({COMPLETED}) | FORFEIT_STATUSES
RESULT_FIELDS = ("home_goals", "away_goals", "home_points", "away_points")


def _match_event(action: int, changes: Mapping, state: Mapping) -> str | None:
    if action != UPDATE:
        return None
    old, new = (changes["status"] if "status" in changes else [state.get("status")] * 2)[:2]
    if old != new:
        if new == CANCELLED:
            return "cancelled"
        if new in FORFEIT_STATUSES:
            return "forfeited"
        if old == SCHEDULED and new == COMPLETED:
            return "result_entered"
        if old in REPORTED_STATUSES and new == SCHEDULED:
            return "match_reopen"
        if old in REPORTED_STATUSES and new in REPORTED_STATUSES:
            return "result_corrected"
    elif new in REPORTED_STATUSES and any(f in changes for f in RESULT_FIELDS):
        return "result_corrected"
    if "scheduled_start" in changes or "field" in changes:
        return "rescheduled"
    return None


def _on_create_delete(created: str, deleted: str) -> Callable:
    def rule(action, changes, state):
        return {CREATE: created, DELETE: deleted}.get(action)

    return rule


def _tournament_event(action: int, changes: Mapping, state: Mapping) -> str | None:
    if action == UPDATE and "is_archived" in changes:
        return "archived" if changes["is_archived"][1] == "True" else "unarchived"
    return None


def _token_event(action: int, changes: Mapping, state: Mapping) -> str | None:
    if action == CREATE:
        return "link_issued"
    if action == UPDATE and changes.get("revoked_at", [None, "None"])[1] != "None":
        return "link_revoked"
    return None


def _live_event(action, changes, state):
    """The clock, the periods and the robots of a match; not its goals."""
    if state.get("type") in ("goal", "goal_removed", "goals_confirmed", "takeover"):
        return None
    return "game_state"


_EVENT_RULES: dict[str, Callable[[int, Mapping, Mapping], str | None]] = {
    "soccer.Match": _match_event,
    "soccer.MatchReferee": _on_create_delete("referee_assigned", "referee_removed"),
    "soccer.MatchCapabilityToken": _token_event,
    "soccer.LiveEvent": _live_event,
    "core.Tournament": _tournament_event,
    "core.TournamentMembership": _on_create_delete("host_added", "host_removed"),
    "core.RoleAssignment": _on_create_delete("role_granted", "role_revoked"),
}


def classify(
    label: str,
    action: int,
    changes: Mapping,
    *,
    record: Mapping | None = None,
    event: str | None = None,
    context: str | None = None,
) -> tuple[str, str | None]:
    """``(category, event)`` of an entry on a ``label`` model.

    ``changes`` maps field names (not attnames) to auditlog's ``[old, new]`` strings;
    ``record`` is the entry's ``unchanged`` values. An explicit ``event`` marker wins over
    the rules; an access event makes the entry an access entry. ``context`` (``gameplay`` or
    ``setup``) sets the category of a ``contextual`` model; elsewhere it is ignored.
    """
    tags = TAGS.get(label)
    category = tags.category if tags else SETUP
    if tags and tags.contextual and context in CONTEXTS:
        category = context
    if event is None and (rule := _EVENT_RULES.get(label)):
        pairs = {k: v for k, v in changes.items() if isinstance(v, list | tuple) and len(v) >= 2}
        state = {**(record or {}), **{k: v[1] for k, v in pairs.items()}}
        event = rule(action, pairs, state)
    if event in ACCESS_EVENTS:
        category = ACCESS
    elif event == "game_state":
        category = GAME_STATE
    return category, event


def source_of(data: Mapping, *, web: bool) -> str:
    """Where an entry's write came from: a ``source`` marker, the referee app's
    ``via_token``, a web request (``web``: a live request context with an address), else
    the system (signals, data fixes, a shell)."""
    if data.get("source"):
        return data["source"]
    if data.get("via_token"):
        return "referee_app"
    return "web" if web else "system"


def check_markers(data: Mapping) -> None:
    """Refuse a ``source`` or ``event`` marker that is not one of the known names."""
    if "source" in data and data["source"] not in SOURCES:
        raise ValueError(f"unknown audit source {data['source']!r}; one of {SOURCES}")
    if "event" in data and data["event"] not in EVENTS:
        raise ValueError(f"unknown audit event {data['event']!r}; one of {EVENTS}")


def check_context_markers(data: Mapping) -> None:
    """Refuse a ``context`` or ``context_match`` marker of the wrong shape."""
    if "context" in data and data["context"] not in CONTEXTS:
        raise ValueError(f"unknown audit context {data['context']!r}; one of {CONTEXTS}")
    if "context_match" in data:
        match = data["context_match"]
        ok = (
            isinstance(match, Mapping)
            and set(match) == {"id", "code"}
            and isinstance(match["id"], int)
            and isinstance(match["code"], str)
        )
        if not ok:
            raise ValueError('context_match must be {"id": <int>, "code": <str>}')


def write_context_of(obj: Model) -> dict:
    """``context`` / ``context_match`` markers the model derives from ``obj`` at write time.

    A row whose parents are gone (a cascade) just has no context.
    """
    tags = tags_for(type(obj))
    if tags is None or not tags.write_context:
        return {}
    try:
        return import_string(tags.write_context.replace(":", "."))(obj) or {}
    except ObjectDoesNotExist:
        return {}


def replaced_involves(label: str, changes: Mapping) -> dict:
    """Ids of the OLD target of a foreign key the entry changed (``Tags.replaced``): one
    query, only when such a key changed. Keys are ``involves`` id keys."""
    tags = TAGS.get(label)
    out: dict[str, set] = {}
    for name, (target, id_keys) in (tags.replaced if tags else {}).items():
        change = changes.get(name)
        if not isinstance(change, list | tuple) or not (old := _ids([change[0]])):
            continue
        rows = apps.get_model(target).objects.filter(pk__in=old).values_list(*id_keys.values())
        for row in rows:
            for key, value in zip(id_keys, row, strict=True):
                out.setdefault(key, set()).update(_ids([value]))
    return {key: sorted(ids) for key, ids in out.items() if ids}


def merge_involves(involves: Mapping, extra: Mapping) -> dict:
    """``involves`` plus ``extra``'s ids (lists are unioned; a match already named stays)."""
    merged = dict(involves)
    for key, value in extra.items():
        if isinstance(value, list):
            merged[key] = sorted(set(merged.get(key, [])) | set(value))
        else:
            merged.setdefault(key, value)
    return merged


def matches_involvement(
    data: Mapping, *, team_id: int | None = None, match_id: int | None = None
) -> bool:
    """Whether an entry's ``additional_data`` shows when filtering for a team and/or a match.

    Involvement always wins (#399): the entry's category is never consulted, so a robot, module
    or inspection line shows for its team, and for the match it happened during.
    """
    involves = data.get("involves") or {}
    if team_id is not None and team_id not in involves.get("team_ids", []):
        return False
    return match_id is None or involves.get(MATCH_ID) == match_id
