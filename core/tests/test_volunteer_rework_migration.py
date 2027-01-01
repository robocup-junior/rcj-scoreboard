"""Migration ``core.0032_volunteer_groups`` on a database that already has the two-sided approval:
what becomes of its groups, applications, beds and mail texts."""

import hashlib
import importlib

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from core.models import MailTemplate, Tournament
from core.people.accommodation_models import AccommodationRequest
from core.people.approval_models import ApprovalGroup
from core.people.models import Person
from core.scopes import junior_execs
from core.tests.factories import TournamentFactory, TournamentMembershipFactory, UserFactory
from core.views.applications import tab_people

BEFORE = [("core", "0031_screen_last_seen_at")]


def forward():
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


@pytest.fixture
def back():
    """Takes the schema back and returns the apps as they were (the factories do not work then);
    everything is migrated again afterwards."""

    def go():
        executor = MigrationExecutor(connection)
        executor.migrate(BEFORE)
        return executor.loader.project_state(BEFORE).apps

    yield go
    forward()


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
def test_the_two_sided_approval_becomes_one_and_keeps_what_was_edited(back, monkeypatch):
    """Slow: it takes the schema back by one migration and forward again."""
    exec_, organizer, elsewhere, loc_member, gone, late = (UserFactory().pk for _ in range(6))
    inactive = UserFactory(is_active=False).pk
    places = [TournamentFactory(approval_mode="international").pk, TournamentFactory().pk]
    past = TournamentFactory(approval_mode="international", is_archived=True).pk
    TournamentMembershipFactory(tournament_id=places[0], user_id=organizer)
    migration = importlib.import_module("core.migrations.0032_volunteer_groups")
    old = {"subject": "Old subject", "html_body": "<p>Old text</p>"}
    digest = hashlib.sha256(f"{old['subject']}\n{old['html_body']}".encode()).hexdigest()
    monkeypatch.setitem(migration.OLD_TEXTS, "accepted", digest[:20])

    apps = back()
    Group, Text = apps.get_model("core", "ApprovalGroup"), apps.get_model("core", "MailTemplate")
    OldPerson = apps.get_model("core", "Person")
    abroad, home = (apps.get_model("core", "Tournament").objects.get(pk=pk) for pk in places)
    old_place = apps.get_model("core", "Tournament").objects.get(pk=past)
    abroad_users = (exec_, organizer, inactive, gone)
    for place, users in ((abroad, abroad_users), (home, [elsewhere]), (old_place, [late])):
        juniors = Group.objects.create(tournament=place, name="Juniors", kind="junior_execs")
        for user in users:
            juniors.members.create(user_id=user)
    for place, user, status in (
        (abroad, exec_, "approved"),
        (abroad, inactive, "approved"),
        (abroad, gone, "declined"),
        (old_place, late, "approved"),
    ):
        OldPerson.objects.create(tournament=place, first_name="J", user_id=user, status=status)
    loc = Group.objects.create(tournament=abroad, name="LOC", side="local")
    Group.objects.create(tournament=abroad, name="Execs", side="international")
    held = OldPerson.objects.create(
        tournament=abroad,
        first_name="A",
        status="held",
        held_side="local",
        hold_until=timezone.now(),
    )
    # One application in every other state, at both kinds of tournament: none of them moves.
    open_ones = {
        OldPerson.objects.create(tournament=place, first_name="S", status=status).pk: status
        for place in (abroad, home)
        for status in ("applied", "waitlist", "declined", "withdrawn")
    }
    changed = OldPerson.objects.create(tournament=abroad, first_name="B", status="approved")
    apps.get_model("core", "AccommodationRequest").objects.create(
        person=changed,
        state="confirmed",
        nights=["2027-04-08"],
        confirmed_nights=["2027-04-08"],
        change_nights=["2027-04-08", "2027-04-09"],
        changed_by_id=loc_member,
        changed_at=timezone.now(),
    )
    half = OldPerson.objects.create(tournament=abroad, first_name="C", status="approved")
    apps.get_model("core", "AccommodationRequest").objects.create(
        person=half,
        state="loc",
        nights=["2027-04-08"],
        confirmed_nights=["2027-04-08"],
        decided_by_id=loc_member,
    )
    # Accepted people get the one league their roles are for, else the one their wishes name.
    League = apps.get_model("core", "League")
    Role = apps.get_model("core", "Role")
    line, vision, _open = (
        League.objects.create(
            tournament=home, name=name, abbrev=name[0], league_type=sport, order=order
        )
        for order, name, sport in (
            (1, "Line", "rescue"),
            (2, "Vision", "soccer"),
            (3, "Open", "soccer"),
        )
    )
    by_role, by_wish, unclear = (
        OldPerson.objects.create(
            tournament=home,
            first_name=name,
            status="approved",
            preferred_roles=[{"role_name": "Helper", "league": "vision", "rank": 1}],
        )
        for name in "DEF"
    )
    for person, sport in ((by_role, "rescue"), (unclear, "soccer")):
        role = Role.objects.create(tournament=home, name=f"{sport} helper", sport=sport)
        person.assignments.create(role=role)
    Text.objects.create(tournament=abroad, purpose="accepted", name="Standard", **old)
    edited = {**old, "subject": "Our own words"}
    Text.objects.create(tournament=home, purpose="accepted", name="Edited", **edited)
    Text.objects.create(tournament=abroad, purpose="approval_waiting", name="Gone", **edited)

    forward()

    place = Tournament.objects.get(pk=abroad.pk)
    # The junior execs stay a group with its members, and nobody becomes an organizer.
    assert [row.user_id for row in place.memberships.all()] == [organizer]
    assert not Tournament.objects.get(pk=home.pk).memberships.exists()
    entry = LogEntry.objects.get(
        object_id=abroad.pk, additional_data__migration="core.0032_volunteer_groups"
    )
    assert entry.changes["approval steps"] == ["none", "all three on"]
    juniors = ApprovalGroup.objects.filter(kind=ApprovalGroup.Kind.JUNIOR_EXECS)
    assert {group.tournament_id for group in juniors} == {*places, past}
    assert juniors.get(tournament=place).members.count() == 4
    assert ApprovalGroup.objects.get(kind=ApprovalGroup.Kind.LOC).pk == loc.pk
    # Only an active, accepted volunteer of the international tournament has the rights.
    active = junior_execs(user__is_active=True, group__tournament=place)
    assert [row.user_id for row in active] == [exec_]
    kept = dict(Person.objects.filter(pk__in=open_ones).values_list("pk", "status"))
    assert kept == open_ones
    # Each waiting application is on the first list, with nothing sent and nothing forgotten.
    waiting = tab_people("waiting", committee=False)
    listed = set(place.people.filter(waiting).values_list("first_name", flat=True))
    assert listed == {"A", "S"}
    assert Person.objects.get(pk=held.pk).status == "applied"
    steps = ("committees_accept", "loc_decides", "acceptance_email_step")
    assert list(Tournament.objects.filter(pk__in=places).order_by("pk").values_list(*steps)) == [
        (True,) * 3,
        (False,) * 3,
    ]
    bed = AccommodationRequest.objects.get(person_id=changed.pk)
    assert bed.confirmed_nights == ["2027-04-08", "2027-04-09"]
    assert (bed.state, bed.decided_by_id) == ("confirmed", loc_member)
    bed = AccommodationRequest.objects.get(person_id=half.pk)
    assert (bed.state, bed.confirmed_nights, bed.decided_by_id) == ("asked", [], None)
    groups = [Person.objects.get(pk=p.pk).group_league_id for p in (by_role, by_wish, unclear)]
    assert groups == [line.pk, vision.pk, None]
    # The standard text goes, so the new one is used; what somebody wrote stays.
    texts = MailTemplate.objects.filter(tournament__in=places).values_list("name", "purpose")
    assert set(texts) == {("Edited", "accepted"), ("Gone", "")}
