import json

import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from core.activity.audit import (
    SITE_MODELS,
    AuditScopeError,
    audit_context,
    log_bulk,
    log_change,
    scoped_models,
    site_entries,
    site_models,
)
from core.models import CheckinPoint, RegionAdmin, User
from core.tests import factories
from inspection.tests import factories as isf
from rescue.tests import factories as rescue_factories
from soccer.models import MatchCapabilityToken, Referee
from soccer.tests import factories as soccer_factories
from tests.helpers import entry_markers

pytestmark = pytest.mark.django_db


def test_every_registered_model_is_scoped():
    assert set(auditlog.get_models()) <= set(scoped_models()) | site_models()
    assert MatchCapabilityToken in scoped_models()
    assert not set(scoped_models()) & site_models()


@pytest.mark.sweep
def test_site_scope_is_only_the_allowlist():
    assert (
        {m._meta.label for m in site_models()}
        == SITE_MODELS
        == {
            "core.User",
            "core.RegionAdmin",
            "core.VolunteerProfile",  # #848: a volunteer's own answers, masked
            "core.PastTournament",  # #850: the site's list, changed by site admins
            "core.OrganizerRequest",
            "core.ShortLink",  # user OK 2026-11-07, ML-09 b
            "core.BackupRun",  # #769, needs the user's OK before merge
            "core.SiteSettings",  # the owner's request 2026-12-20 (#753): log admin setting changes
            "core.UnconfirmedApplication",  # #849: hidden from organizers until it is confirmed
            # The regions: everything is in the log except secret ballots (dbscoach,
            # 29 December 2026). Each entry names its region (regional/models/audit.py).
            "regional.Profile",
            "regional.Region",
            "regional.Member",
            "regional.Seat",
            "regional.Institution",
            "regional.InstitutionAdmin",
            "regional.StandInTeam",
            "regional.Invitation",
            "regional.BylawsVersion",
            "regional.Election",
            "regional.Option",
            "regional.Endorsement",
            "regional.Voter",
            "regional.RollEntry",
            "regional.OpenVote",
        }
    )


#: Models auditlog does not watch, and why. A new model fails the test below until it is
#: registered (``core.activity.audit.audit_register``) or listed here. Message templates, short links
#: and team followers left the list on 2026-11-07 (user OK, ML-09 b); the document types and the Line
#: tile designs on 2026-12-17 (the user's approval of Shape 40: a tournament's copies are logged, the
#: site library rows are not).
UNAUDITED = {
    "core.PendingToast": "transient UI message",
    "core.UserPreference": "personal UI state",
    "core.OutboundEmail": "the send log (composed mail and notifications) is its own record",
    "core.NotificationRecipientState": "planner bookkeeping: who was baselined",
    "core.NotifiedItemState": "planner bookkeeping: what each person was last told",
    "core.NotifierStatus": "worker heartbeat singleton",
    "soccer.MatchCapabilityToken": (
        "scoped but not registered: revokes are logged by hand and the secret hash must "
        "never reach the log"
    ),
    "soccer.LiveEvent": "logged by hand, each event once; heartbeats are none (user, 2026-12-29)",
    "soccer.ControllerUpdate": (
        "raw controller updates; each change of the game is logged as a LiveEvent"
        " (user, 2026-12-29)"
    ),
    "soccer.LiveState": "the live clock and score, rewritten every few seconds; never a result",
    "soccer.RefereePlanDraft": "a proposal of the referee planner, not tournament data",
    "soccer.ResultSubmission": "idempotency record; the match write it guards is logged",
    "rescue.RescueLeagueConfig": "waits for the Rescue people (NB-28): per-league Rescue settings",
    "rescue.RescueRankingConfig": "waits for the Rescue people (NB-28): per-stage ranking settings",
    "rescue.RescueTechnicalChallengeScore": "waits for the Rescue people (NB-28): hand-entered scores",
    "documents.SubmissionImage": "inline image upload; the answer change itself is logged",
    "documents.SubmissionVersion": "a copy of each hand-in save; the hand-in change itself is logged",
    "regional.Ballot": (
        "a secret ballot: nothing stored may tie it to a person, and an entry would carry "
        "the time and the account of the request (dbscoach, 29 December 2026)"
    ),
    "regional.KeyCopy": (
        "a voter's locked key, written and deleted by the browser around voting: the time "
        "of an entry could point from a ballot to its voter"
    ),
}
#: Many-to-many fields of audited models that are not in their ``m2m_fields``, and why.
UNLOGGED_LINKS = {
    "documents.Document.linked_files": "derived from the description, which is audited",
    "soccer.Match.referees": "through soccer.MatchReferee, whose rows are audited",
    "core.TeamEvent.staff_referees": "through core.TeamEventReferee, whose rows are audited",
    "core.TeamEvent.staff_users": "through core.TeamEventUser, whose rows are audited",
    "core.User.groups": "Django groups are unused: access comes from memberships and grants",
    "core.User.user_permissions": "Django permissions are unused, as for groups",
    "interviews.Interview.calendar_items": "which drafts Schedule made, to replace them; the "
    "calendar items themselves are audited",
}
_APPS = {"core", "soccer", "rescue", "documents", "inspection", "interviews", "regional"}


def _project_models():
    return [
        model
        for model in apps.get_models()
        if model._meta.app_label in _APPS and not model._meta.auto_created
    ]


NEEDS_OK = "needs the user's OK (audit-log-complete)"

#: The keys of ``UNAUDITED``, frozen. The audit log is complete (user, 2026-11-06): a model
#: joins ``UNAUDITED`` only when the user says so. Changing this tuple needs that OK as well.
UNAUDITED_KEYS = (
    "core.PendingToast",
    "core.UserPreference",
    "core.OutboundEmail",
    "core.NotificationRecipientState",
    "core.NotifiedItemState",
    "core.NotifierStatus",
    "soccer.MatchCapabilityToken",
    "soccer.LiveEvent",
    "soccer.ControllerUpdate",
    "soccer.LiveState",
    "soccer.RefereePlanDraft",
    "soccer.ResultSubmission",
    "rescue.RescueLeagueConfig",
    "rescue.RescueRankingConfig",
    "rescue.RescueTechnicalChallengeScore",
    "documents.SubmissionImage",
    "documents.SubmissionVersion",
    "regional.Ballot",
    "regional.KeyCopy",
)


@pytest.mark.sweep
def test_unaudited_is_the_frozen_list():
    added = sorted(set(UNAUDITED) - set(UNAUDITED_KEYS))
    removed = sorted(set(UNAUDITED_KEYS) - set(UNAUDITED))
    assert not added, f"UNAUDITED gained {added}: {NEEDS_OK}"
    assert not removed, f"UNAUDITED lost {removed}: update UNAUDITED_KEYS ({NEEDS_OK})"
    assert len(UNAUDITED_KEYS) == len(set(UNAUDITED_KEYS))


@pytest.mark.sweep
def test_every_model_is_audited_or_exempt():
    unlisted = [
        model._meta.label
        for model in _project_models()
        if not auditlog.contains(model) and model._meta.label not in UNAUDITED
    ]
    assert not unlisted, (
        f"Register with core.activity.audit.audit_register (adding to UNAUDITED {NEEDS_OK}): {unlisted}"
    )
    audited = [m._meta.label for m in _project_models() if auditlog.contains(m)]
    assert not set(audited) & set(UNAUDITED), f"audited models listed as exempt: {NEEDS_OK}"
    assert set(UNAUDITED) <= {m._meta.label for m in _project_models()}, (
        f"stale or unknown UNAUDITED rows: {NEEDS_OK}"
    )
    assert all(reason.strip() for reason in UNAUDITED.values())


@pytest.mark.sweep
def test_every_audited_link_is_logged_or_exempt():
    links = {
        f"{model._meta.label}.{field.name}"
        for model in auditlog.get_models()
        for field in model._meta.many_to_many
        if field.name not in auditlog._registry[model]["m2m_fields"]
    }
    assert links == set(UNLOGGED_LINKS)


# (factory, how to reach the tournament from the object, a CharField to rename or None)
STAMPED = [
    (factories.TournamentFactory, lambda o: o, "name"),
    (factories.LeagueFactory, lambda o: o.tournament, "name"),
    (factories.StageFactory, lambda o: o.league.tournament, "name"),
    (factories.TeamFactory, lambda o: o.league.tournament, "name"),
    (factories.StageEntryFactory, lambda o: o.stage.league.tournament, None),
    (factories.StageRoundFactory, lambda o: o.stage.league.tournament, None),
    (factories.FieldFactory, lambda o: o.tournament, "name"),
    (factories.TournamentMembershipFactory, lambda o: o.tournament, None),
    (factories.RoleFactory, lambda o: o.tournament, "name"),
    (factories.PersonFactory, lambda o: o.tournament, "first_name"),
    (factories.RoleAssignmentFactory, lambda o: o.person.tournament, None),
    (soccer_factories.MatchFactory, lambda o: o.stage.league.tournament, "comment"),
    (soccer_factories.ScheduleTemplateFactory, lambda o: o.tournament, None),
    (isf.LeagueInspectionFactory, lambda o: o.league.tournament, None),
    (isf.RobotFactory, lambda o: o.team.league.tournament, None),
    (isf.InspectionPointFactory, lambda o: o.league.tournament, "name"),
    (soccer_factories.ModuleFactory, lambda o: o.tournament, None),
    (isf.InspectionFactory, lambda o: o.robot.team.league.tournament, None),
    (isf.PhotoFactory, lambda o: o.robot.team.league.tournament, None),
    (soccer_factories.RefereeFactory, lambda o: o.tournament, None),
    (soccer_factories.PersonAvailabilityFactory, lambda o: o.person.tournament, None),
    (soccer_factories.RefereeLeagueEligibilityFactory, lambda o: o.referee.tournament, None),
    (soccer_factories.RefereeTeamConflictFactory, lambda o: o.referee.tournament, None),
    (soccer_factories.MatchRefereeFactory, lambda o: o.match.stage.league.tournament, None),
    (soccer_factories.SoccerStageConfigFactory, lambda o: o.stage.league.tournament, None),
    (soccer_factories.FieldAvailabilityFactory, lambda o: o.field.tournament, None),
    (soccer_factories.FieldHoursDayFactory, lambda o: o.field.tournament, None),
    (rescue_factories.RescueRoundFactory, lambda o: o.stage.league.tournament, "name"),
    (rescue_factories.RescueFieldFactory, lambda o: o.tournament, "name"),
    (rescue_factories.RescueMapFactory, lambda o: o.stage.league.tournament, "name"),
    (rescue_factories.RescueRunFactory, lambda o: o.stage.league.tournament, None),
]


# The default run checks one model per shape (a tournament, a renamed row, one without a rename, a
# through row, a Rescue row); the sweep runs every audited model.
_DEFAULT_STAMPED = {"Tournament", "Team", "MatchReferee", "RescueMap"}
_STAMPED_PARAMS = [
    pytest.param(
        *row,
        id=row[0]._meta.model.__name__,
        marks=() if row[0]._meta.model.__name__ in _DEFAULT_STAMPED else pytest.mark.sweep,
    )
    for row in STAMPED
]


@pytest.mark.sweep
@pytest.mark.parametrize(("factory", "tournament_of", "rename"), _STAMPED_PARAMS)
def test_create_update_delete_are_stamped(factory, tournament_of, rename):
    obj = factory()
    tournament_pk = tournament_of(obj).pk
    if rename:
        setattr(obj, rename, "Renamed")
        obj.save()

    entries = LogEntry.objects.get_for_object(obj)
    expected = (
        {LogEntry.Action.CREATE, LogEntry.Action.UPDATE} if rename else {LogEntry.Action.CREATE}
    )
    assert {e.action for e in entries} == expected
    assert all(e.additional_data["tournament_id"] == tournament_pk for e in entries)

    model, pk = type(obj), obj.pk
    obj.delete()
    deletion = LogEntry.objects.get_for_model(model).get(
        object_pk=str(pk), action=LogEntry.Action.DELETE
    )
    assert deletion.additional_data["tournament_id"] == tournament_pk


@pytest.mark.sweep
def test_cascade_delete_entries_are_scoped():
    league = factories.LeagueFactory()
    # A placeholder match: team FKs are PROTECT, so a played one would block the cascade.
    soccer_factories.MatchFactory(
        stage=factories.StageFactory(league=league), home_team=None, away_team=None
    )
    factories.TeamFactory(league=league)
    last_pk = LogEntry.objects.latest("pk").pk

    league.delete()

    deletes = LogEntry.objects.filter(pk__gt=last_pk, action=LogEntry.Action.DELETE)
    # The league, its stage, the match, the team and the league's ranking settings (its graph).
    assert deletes.count() == 5
    assert {e.additional_data["tournament_id"] for e in deletes} == {league.tournament_id}


def test_an_entry_in_the_wrong_scope_is_refused_and_a_right_one_is_not(tournament):
    """The scope must be the logged object's own: its tournament, or the site for site models."""
    from core.models import NotifierStatus

    team = factories.TeamFactory()
    other = factories.TournamentFactory()
    user = factories.UserFactory()
    assert other.pk != team.league.tournament_id
    link = NotifierStatus.objects.create()
    elsewhere = factories.LeagueFactory()
    own = {"tournament_id": team.league.tournament_id}
    before = LogEntry.objects.count()

    def refused(obj, data):
        with pytest.raises(AuditScopeError), transaction.atomic():
            LogEntry.objects.log_create(
                obj, action=LogEntry.Action.UPDATE, changes={}, additional_data=data
            )

    # Neither tournament-scoped nor a site model.
    with pytest.raises(AuditScopeError), transaction.atomic():
        LogEntry.objects.log_create(link, action=LogEntry.Action.CREATE, changes={})
    # A tournament model can't slip out of its tournament by claiming the site scope.
    for data in ({"scope": "site"}, {**own, "scope": "site"}):
        refused(team, data)
    # A site model names no tournament, and always names its scope.
    refused(user, {"scope": "site", "tournament_id": tournament.pk})
    refused(user, {})
    # The id must be the logged object's own tournament, not just any integer ...
    refused(team, {"tournament_id": other.pk})
    # ... also when the entry is built by hand, without the object at hand.
    kwargs = {
        "content_type": ContentType.objects.get_for_model(team),
        "object_pk": str(team.pk),
        "object_repr": str(team),
        "action": LogEntry.Action.UPDATE,
        "changes": {},
    }
    with pytest.raises(AuditScopeError), transaction.atomic():
        LogEntry.objects.create(**kwargs, additional_data={"tournament_id": other.pk})
    # A tournament is its own scope.
    with pytest.raises(AuditScopeError), transaction.atomic():
        LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(other),
            object_pk=str(other.pk),
            object_repr=str(other),
            action=LogEntry.Action.UPDATE,
            changes={},
            additional_data={"tournament_id": tournament.pk},
        )
    # The markers cannot be forged through log_change or an audit context either.
    for extra in ({"scope": "site"}, {"tournament_id": 1}):
        with pytest.raises(AuditScopeError):
            log_change(user, action=LogEntry.Action.UPDATE, changes={}, extra=extra)
        with pytest.raises(AuditScopeError):
            log_change(team, action=LogEntry.Action.UPDATE, changes={}, extra=extra)
        with pytest.raises(AuditScopeError), audit_context(additional_data=extra):
            pass
    # Moving an object to another tournament is refused.
    team.league = elsewhere
    with pytest.raises(AuditScopeError):
        team.save()
    # So is taking a row of the site for one tournament.
    point = CheckinPoint.objects.create(name="Front desk")
    point.tournament = tournament
    with pytest.raises(AuditScopeError):
        point.save()
    assert LogEntry.objects.count() == before

    LogEntry.objects.create(**kwargs, additional_data=own)  # its own tournament is fine
    team2 = factories.TeamFactory(league=factories.LeagueFactory(tournament=other))
    entry = log_change(team2, action=LogEntry.Action.UPDATE, changes={}, extra={"operation": "x"})
    assert entry_markers(entry) == {"operation": "x", "tournament_id": other.pk}
    team = factories.TeamFactory()
    both = log_bulk([team, team2], action=LogEntry.Action.UPDATE, changes_for=lambda t: {})
    assert [e.additional_data["tournament_id"] for e in both] == [
        team.league.tournament_id,
        other.pk,
    ], "log_bulk stamps each object's own tournament"
    team.league = factories.LeagueFactory(tournament=team.league.tournament)
    team.save()  # moving within its tournament is allowed


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("factory", "rename"),
    [
        (factories.UserFactory, "first_name"),
        pytest.param(factories.RegionAdminFactory, None, marks=pytest.mark.sweep),
        pytest.param(factories.OrganizerRequestFactory, "message", marks=pytest.mark.sweep),
    ],
    ids=["User", "RegionAdmin", "OrganizerRequest"],
)
def test_site_models_are_logged_without_a_tournament(factory, rename):
    obj = factory()
    if rename:
        setattr(obj, rename, "Renamed")
        obj.save()
    model, pk = type(obj), obj.pk
    obj.delete()

    entries = LogEntry.objects.get_for_model(model).filter(object_pk=str(pk))
    expected = {LogEntry.Action.CREATE, LogEntry.Action.DELETE}
    if rename:
        expected.add(LogEntry.Action.UPDATE)
    assert {e.action for e in entries} == expected
    for entry in entries:
        assert entry.additional_data["scope"] == "site"
        assert "tournament_id" not in entry.additional_data
    assert set(site_entries().filter(content_type__model=model._meta.model_name)) == set(entries)


@pytest.mark.sweep
def test_site_entries_stay_off_every_tournament_activity(tournament):
    with audit_context(additional_data={"operation": "x"}):
        RegionAdmin.objects.create(user=factories.UserFactory(), region=tournament.region)
    entry = site_entries().get(content_type__model="regionadmin")
    assert entry.additional_data["operation"] == "x"  # markers still apply
    # The Activity page and its CSV read one tournament's entries only (``activity_queryset``).
    from core.activity.page import ActivityFilter, activity_queryset

    assert entry not in activity_queryset(tournament, ActivityFilter())
    assert not site_entries().filter(additional_data__has_key="tournament_id").exists()


@pytest.mark.sweep
def test_user_password_and_logins_stay_out_of_the_log():
    user = factories.UserFactory()
    last = LogEntry.objects.latest("pk").pk
    user.set_password("new-secret-password")
    user.save()
    user.last_login = user.date_joined
    user.save(update_fields=["last_login"])

    assert not LogEntry.objects.filter(pk__gt=last).exists()
    created = LogEntry.objects.get_for_object(user).get(action=LogEntry.Action.CREATE)
    assert "password" not in created.changes and "last_login" not in created.changes
    assert user.password not in str(created.changes)


@pytest.mark.sweep
def test_deleting_a_user_logs_the_hosts_it_removes(tournament):
    membership = factories.TournamentMembershipFactory(tournament=tournament)
    user_pk = membership.user_id
    User.objects.get(pk=user_pk).delete()

    removed = LogEntry.objects.get_for_object(membership).get(action=LogEntry.Action.DELETE)
    assert removed.additional_data["tournament_id"] == tournament.pk
    assert site_entries().filter(object_pk=str(user_pk), action=LogEntry.Action.DELETE).exists()


@pytest.mark.sweep
def test_update_entries_store_the_rest_of_the_record(tournament):
    referee = soccer_factories.RefereeFactory(
        tournament=tournament, experience_level=3, past_events=None
    )
    referee.active = False
    referee.save()
    referee.delete()
    created, updated, deleted = LogEntry.objects.filter(content_type__model="referee").order_by(
        "pk"
    )

    assert "unchanged" not in created.additional_data
    assert "unchanged" not in deleted.additional_data
    unchanged = updated.additional_data["unchanged"]
    assert unchanged["organizations"] == "[]"
    assert "active" not in unchanged  # the entry's own change, not repeated
    assert unchanged["past_events"] == "None"  # None is stored, so a missing field means unknown

    # Deferred fields stay out of the stored record.
    referee = soccer_factories.RefereeFactory(
        tournament=tournament, organizations=["School"], experience_level=3, past_events=4
    )
    deferred = Referee.objects.defer("organizations", "experience_level").get(pk=referee.pk)
    deferred.active = False
    deferred.save(update_fields=["active"])
    unchanged = (
        LogEntry.objects.get_for_object(referee)
        .get(action=LogEntry.Action.UPDATE)
        .additional_data["unchanged"]
    )
    assert "organizations" not in unchanged and "experience_level" not in unchanged
    assert unchanged["past_events"] == "4"

    # A hand-written update, written after an update(): ``match`` still holds the old values.
    match = soccer_factories.MatchFactory(comment="kept")
    entry = log_change(
        match,
        action=LogEntry.Action.UPDATE,
        changes={"home_goals": ["None", "2"], "reported_by_id": ["None", "7"]},
    )
    unchanged = entry.additional_data["unchanged"]
    assert unchanged["comment"] == "kept"
    assert "home_goals" not in unchanged and "reported_by" not in unchanged
    assert "version" not in unchanged  # excluded from Match's registration
    assert "updated_at" not in unchanged  # auto_now: stamped after the entry is written


# Keys that hold a database id: their digits can match a "secret" by chance. Nothing else
# is skipped, so personal data under an ``_id`` name (``external_id``) stays in the scan.
_DATABASE_ID_KEYS = frozenset({"id", "pk", "tournament_id", "user_id"})


def _without_times(data):
    """``data`` minus its timestamps and database ids, whose digits can hold a secret by chance
    (``…:27.6``, ``tournament_id: 27``): a primary key depends on the tests that ran before."""
    if isinstance(data, dict):
        return {
            k: _without_times(v)
            for k, v in data.items()
            if k not in {"created_at", "updated_at"} | _DATABASE_ID_KEYS
        }
    if isinstance(data, list):
        return [_without_times(v) for v in data]
    return data


_MASKED_OR_EMPTY = {"[redacted]", "", "None"}  # "None": the value before the row existed


def _values_under(data, key):
    """Every value stored under ``key`` anywhere in ``data``, lists flattened."""
    if isinstance(data, dict):
        for k, v in data.items():
            if k == key:
                yield from (v if isinstance(v, list) else [v])
            else:
                yield from _values_under(v, key)
    elif isinstance(data, list):
        for v in data:
            yield from _values_under(v, key)


@pytest.mark.sweep
def test_volunteer_personal_data_stays_masked(tournament):
    # Fixed names and email: the factory sequences count up over the whole test run, so
    # ``Vol27`` or ``volunteer31@`` would hold a "secret" digit pair by chance.
    volunteer = factories.PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.test",
        notes="allergic to peanuts",
        preferences="maze judge",
        languages="Basque",
        referee_answers={"conflict_note": "my cousin coaches Zebra"},
    )
    volunteer.referee_answers = {"conflict_note": "my aunt coaches Yak"}
    volunteer.languages = "Welsh"
    volunteer.age = 31
    volunteer.english_proficiency = "native"
    volunteer.notes = ""
    volunteer.first_name = "Renamed"
    volunteer.save()
    created, updated = LogEntry.objects.get_for_object(volunteer).order_by("pk")

    entries = [created.changes, created.additional_data, updated.changes, updated.additional_data]
    text = json.dumps(_without_times(entries))
    for secret in ("female", "Basque", "Welsh", "peanuts", "maze", "Zebra", "Yak"):
        assert secret not in text
    # Short values (an age, a country code) are checked by field, not by searching the text:
    # their digits and letters turn up in ids by chance (``tournament: "277"`` held "27").
    for entry in entries:
        for field in (
            "gender",
            "age",
            "country",
            "region",
            "english_proficiency",
            "notes",
            "preferences",
            "languages",
            "application_note",
            "referee_answers",
        ):
            for value in _values_under(entry, field):
                assert value in _MASKED_OR_EMPTY, (field, value)
    # ...and the languages that were really written are among the masked ones, not just absent.
    assert (created.changes["languages"], updated.changes["languages"]) == (
        ["None", "[redacted]"],
        ["[redacted]", "[redacted]"],
    )
    assert (created.changes["age"], updated.changes["age"]) == (
        ["None", "[redacted]"],
        ["[redacted]", "[redacted]"],
    )
    assert updated.changes["notes"] == ["[redacted]", ""]  # cleared, still visible as cleared
    assert updated.changes["first_name"][1] == "Renamed"
    assert updated.additional_data["unchanged"]["gender"] == "[redacted]"
    assert updated.additional_data["unchanged"]["country"] == "[redacted]"


def test_volunteer_role_bulk_write_and_assignments_are_logged(tournament):
    from core.forms.volunteer import VolunteerRoleCreateForm
    from core.people.service import give_role, take_role

    league = factories.LeagueFactory(tournament=tournament)
    form = VolunteerRoleCreateForm(
        data={"name": "Judge", "position": 1, "leagues": [league.pk]}, tournament=tournament
    )
    assert form.is_valid(), form.errors
    (role,) = form.save()
    assert LogEntry.objects.get_for_object(role).filter(action=LogEntry.Action.CREATE).exists()

    volunteer = factories.PersonFactory(tournament=tournament)
    assignment, _ = give_role(volunteer, role)
    created = LogEntry.objects.get_for_object(assignment).get(action=LogEntry.Action.CREATE)
    assert created.additional_data["tournament_id"] == tournament.pk
    take_role(volunteer, role)
    assert (
        LogEntry.objects.get_for_object(assignment).filter(action=LogEntry.Action.DELETE).exists()
    )


@pytest.mark.sweep
@pytest.mark.django_db
def test_message_templates_and_short_links_write_entries_the_click_counter_does_not():
    """ML-09 b: both are audited. A template belongs to its tournament, a short link is a site
    entry without its click counter; a built-in template without a tournament writes nothing."""
    from auditlog.models import LogEntry

    from core.tests.factories import MailTemplateFactory, ShortLinkFactory, TournamentFactory

    tournament = TournamentFactory()
    template = MailTemplateFactory(tournament=tournament, name="Hello", is_system=False)
    entry = LogEntry.objects.get(object_pk=str(template.pk), content_type__model="mailtemplate")
    assert entry.additional_data["tournament_id"] == tournament.pk
    before = LogEntry.objects.count()
    MailTemplateFactory(tournament=None, name="Built-in", is_system=True)
    assert LogEntry.objects.count() == before

    link = ShortLinkFactory()
    created = LogEntry.objects.get(object_pk=str(link.pk), content_type__model="shortlink")
    assert created.additional_data["scope"] == "site"
    link.click_count += 1
    link.save()
    assert (
        LogEntry.objects.filter(object_pk=str(link.pk), content_type__model="shortlink").count()
        == 1
    )
