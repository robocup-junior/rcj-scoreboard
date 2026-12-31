"""Migrations ``core.0032_volunteer_groups``, ``core.0033_volunteer_profile`` and
``core.0034_registration_and_accommodation`` on a database that already has the two-sided approval:
what becomes of its groups, applications, beds, mail texts (also in ``core.0036_template_topics``)
and profiles."""

import datetime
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
from core.people.profile import VolunteerProfile
from core.tests.factories import TournamentFactory, TournamentMembershipFactory, UserFactory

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
    """Slow: it takes the schema back by several migrations and forward again."""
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
    profile = apps.get_model("core", "VolunteerProfile").objects.create(user_id=exec_, age=30)
    held = OldPerson.objects.create(tournament=abroad, first_name="A", status="held")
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
    Text.objects.create(tournament=abroad, purpose="bed_declined", name="No bed", **edited)
    own = Text.objects.create(tournament=home, name="Role: Helper", **edited)
    Role.objects.filter(tournament=home, sport="rescue").update(acceptance_template=own)

    forward()

    place = Tournament.objects.get(pk=abroad.pk)
    # Junior execs decided at the international event only, and only while they could: with an
    # active account and accepted (or an organizer already), before the archive.
    assert {row.user_id for row in place.memberships.all()} == {exec_, organizer}
    assert not Tournament.objects.get(pk=past).memberships.exists()
    entry = LogEntry.objects.get(
        object_id=abroad.pk, additional_data__migration="core.0032_volunteer_groups"
    )
    assert entry.changes["junior execs of Juniors not made organizers"] == ["0", "2"]
    assert not Tournament.objects.get(pk=home.pk).memberships.exists()
    assert [group.pk for group in ApprovalGroup.objects.all()] == [loc.pk]
    assert Person.objects.get(pk=held.pk).status == "applied"
    bed = AccommodationRequest.objects.get(person_id=changed.pk)
    assert bed.confirmed_nights == ["2027-04-08", "2027-04-09"]
    assert (bed.state, bed.decided_by_id) == ("confirmed", loc_member)
    # 0034: who asked for a bed has said that they need it, for the nights they asked for.
    stay = (datetime.date(2027, 4, 8), datetime.date(2027, 4, 9))
    assert (bed.answer, bed.arrives_on, bed.leaves_on) == ("needed", *stay)
    entry = LogEntry.objects.get(
        object_id=abroad.pk,
        additional_data__migration="core.0034_registration_and_accommodation",
    )
    assert entry.changes["bed requests answered as needed"] == ["0", "2"]
    bed = AccommodationRequest.objects.get(person_id=half.pk)
    assert (bed.state, bed.confirmed_nights, bed.decided_by_id) == ("asked", [], None)
    groups = [Person.objects.get(pk=p.pk).group_league_id for p in (by_role, by_wish, unclear)]
    assert groups == [line.pk, vision.pk, None]
    # 0033: the age becomes a year of birth, and what the form asked it goes on asking.
    year = profile.updated_at.year - 30
    now = VolunteerProfile.objects.get(pk=profile.pk)
    assert (now.birth_year, now.dietary) == (year, None), "nobody asked for a diet yet"
    home_now = Tournament.objects.get(pk=home.pk)
    for place_now, asks in ((place, True), (home_now, False)):
        assert (place_now.visa_letters_offered, place_now.symposium_enabled) == (asks, asks)
    support = Person.objects.filter(accommodation_support=True)
    assert set(support.values_list("pk", flat=True)) == {changed.pk, half.pk}
    # The standard text goes, so the new one is used; what somebody wrote stays.
    # 0036: a declined bed and a role's own email are matters of volunteers.
    topics = dict(MailTemplate.objects.exclude(topic="teams").values_list("name", "topic"))
    assert topics == {"No bed": "accommodation", "Role: Helper": "applications"}
    texts = MailTemplate.objects.filter(tournament__in=places).values_list("name", "purpose")
    assert set(texts) == {
        ("Edited", "accepted"),
        ("Gone", ""),
        ("No bed", ""),
        ("Role: Helper", ""),
    }
