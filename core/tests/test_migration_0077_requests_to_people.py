"""0076-0078: each volunteer request folds into the requester's Person (one per user per tournament)."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0075_person")]
AFTER = [("core", "0078_delete_volunteerrequest")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def _tournament(apps, slug="t"):
    return apps.get_model("core", "Tournament").objects.create(
        name=slug, slug=slug, region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )


def _user(apps, email):
    return apps.get_model("core", "User").objects.create(username=email, email=email)


def _league(apps, tournament, name, abbrev, order):
    return apps.get_model("core", "League").objects.create(
        tournament_id=tournament.pk, name=name, abbrev=abbrev, order=order
    )


def _request(apps, tournament, user, **extra):
    fields = {"first_name": "Anna", "last_name": "Berg", **extra}
    return apps.get_model("core", "VolunteerRequest").objects.create(
        tournament_id=tournament.pk, user_id=user.pk, **fields
    )


def test_request_and_volunteer_of_one_user_become_one_person(old_apps):
    t = _tournament(old_apps)
    u = _user(old_apps, "anna@x.org")
    decider = _user(old_apps, "host@x.org")
    old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="Anna", last_name="Berg", email="Anna@x.org", user_id=u.pk
    )
    first = _league(old_apps, t, "Soccer Open", "SO", 1)
    second = _league(old_apps, t, "Soccer Lightweight", "SL", 2)
    decided_at = datetime.datetime(2026, 1, 1, 9, tzinfo=datetime.UTC)
    request = _request(
        old_apps, t, u, status="approved", decided_by_id=decider.pk, decided_at=decided_at
    )
    request.leagues.set([first])
    request.can_leagues.set([second])

    new_apps = _migrate(AFTER)

    people = new_apps.get_model("core", "Person").objects.filter(tournament_id=t.pk)
    assert people.count() == 1
    person = people.get(user_id=u.pk)
    assert person.status == "approved"
    assert person.decided_by_id == decider.pk and person.decided_at == decided_at
    assert person.wants_referee is True
    # The preferred league ranks before the one they only can referee.
    assert person.preferred_roles == [
        {"rank": 1, "role_name": "Referee", "league": "Soccer Open"},
        {"rank": 2, "role_name": "Referee", "league": "Soccer Lightweight"},
    ]
    assert "VolunteerRequest" not in {m.__name__ for m in new_apps.get_models()}


def test_a_person_with_the_same_email_but_no_account_is_linked(old_apps):
    t = _tournament(old_apps)
    u = _user(old_apps, "Anna@X.org")
    old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="A", last_name="B", email="anna@x.org"
    )
    _request(old_apps, t, u, status="pending")

    new_apps = _migrate(AFTER)

    person = new_apps.get_model("core", "Person").objects.get(tournament_id=t.pk)
    assert person.user_id == u.pk
    assert person.status == "approved"  # never lowered by a waiting request


def test_pending_request_without_volunteer_becomes_applied_person(old_apps):
    t = _tournament(old_apps)
    u = _user(old_apps, "Carl@x.org")
    link = old_apps.get_model("core", "JoinLink").objects.create(
        tournament_id=t.pk, code="ABCD2345", label="Soccer"
    )
    request = _request(
        old_apps,
        t,
        u,
        first_name="Carl",
        last_name="Dahl",
        note="Weekends only",
        referee=False,
        join_link_id=link.pk,
    )

    new_apps = _migrate(AFTER)

    person = new_apps.get_model("core", "Person").objects.get(tournament_id=t.pk)
    assert person.status == "applied"
    assert person.applied_at == request.created_at
    assert (person.first_name, person.last_name) == ("Carl", "Dahl")
    assert person.email == "carl@x.org"
    assert person.user_id == u.pk
    assert person.application_note == "Weekends only"
    assert person.wants_referee is False
    assert person.join_link_id == link.pk
    assert person.preferred_roles == []
    assert person.decided_by_id is None and person.decided_at is None


def test_denied_request_becomes_declined_person(old_apps):
    t = _tournament(old_apps)
    u = _user(old_apps, "dora@x.org")
    host = _user(old_apps, "host@x.org")
    _request(old_apps, t, u, status="denied", decided_by_id=host.pk)

    new_apps = _migrate(AFTER)

    person = new_apps.get_model("core", "Person").objects.get(tournament_id=t.pk)
    assert person.status == "declined"
    assert person.decided_by_id == host.pk


def test_a_later_request_raises_a_declined_person_but_never_lowers_one(old_apps):
    t = _tournament(old_apps)
    asked_again = _user(old_apps, "e@x.org")
    _request(old_apps, t, asked_again, status="denied")
    _request(old_apps, t, asked_again, status="pending", note="Second try")
    approved_first = _user(old_apps, "f@x.org")
    _request(old_apps, t, approved_first, status="approved")
    _request(old_apps, t, approved_first, status="denied")

    new_apps = _migrate(AFTER)

    Person = new_apps.get_model("core", "Person")
    again = Person.objects.get(user_id=asked_again.pk)
    assert again.status == "applied" and again.application_note == "Second try"
    assert Person.objects.get(user_id=approved_first.pk).status == "approved"
    assert Person.objects.count() == 2


def test_each_tournament_gets_a_summary_audit_entry_with_the_counts(old_apps):
    t = _tournament(old_apps)
    quiet = _tournament(old_apps, slug="quiet")
    _request(old_apps, t, _user(old_apps, "a@x.org"), status="pending")
    asked_again = _user(old_apps, "b@x.org")
    _request(old_apps, t, asked_again, status="denied")
    _request(old_apps, t, asked_again, status="pending")  # added once, ends applied
    _request(old_apps, t, _user(old_apps, "c@x.org"), status="approved")
    _request(old_apps, t, _user(old_apps, "d@x.org"), status="denied")
    old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="E", last_name="F", email="E@x.org"
    )
    _request(old_apps, t, _user(old_apps, "e@x.org"), status="pending")  # links that person

    new_apps = _migrate(AFTER)

    entries = [
        e
        for e in new_apps.get_model("auditlog", "LogEntry").objects.all()
        if (e.additional_data or {}).get("migration") == "core.0077_requests_to_people"
    ]
    (entry,) = entries  # none for the tournament without requests
    assert entry.object_id == t.pk != quiet.pk
    assert entry.additional_data["tournament_id"] == t.pk
    assert entry.changes == {
        "volunteer requests": ["6", "0"],
        "people added as applied": ["0", "2"],
        "people added as approved": ["0", "1"],
        "people added as declined": ["0", "1"],
        "people linked to the requester's account": ["0", "1"],
    }
