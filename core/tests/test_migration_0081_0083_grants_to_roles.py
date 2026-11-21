"""0081-0083: staff grants become role assignments on the holder's one Person, every tournament
gets its built-in roles, the excluded defaults become a default role list and a join link's role
keys become roles."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.roles import ROLES

BEFORE = [("core", "0080_role_sport_backfill"), ("documents", "0001_initial")]
AFTER = [("core", "0083_drop_staff_grant")]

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


def _tournament(apps, slug="t", **extra):
    return apps.get_model("core", "Tournament").objects.create(
        name=slug,
        slug=slug,
        region="germany",
        start_date="2026-01-01",
        end_date="2026-01-02",
        **extra,
    )


def _user(apps, email, **extra):
    return apps.get_model("core", "User").objects.create(email=email, **extra)


def _grant(apps, tournament, user, key, granted_by=None):
    return apps.get_model("core", "StaffGrant").objects.create(
        tournament_id=tournament.pk, user_id=user.pk, role=key, granted_by=granted_by
    )


def _assignments(apps):
    return list(
        apps.get_model("core", "RoleAssignment")
        .objects.select_related("role", "person")
        .order_by("role__permission")
    )


def test_grant_holder_with_volunteer_record_gets_assignment_on_that_person(old_apps):
    """Review Focus 3: the grant lands on the volunteer whose e-mail differs only in case."""
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    Person = old_apps.get_model("core", "Person")
    person = Person.objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="L", email="Ada@Example.org"
    )
    _grant(old_apps, t, ada, "soccer.scorekeeper")
    _grant(old_apps, t, ada, "rescue.judge")

    new_apps = _migrate(AFTER)

    people = list(new_apps.get_model("core", "Person").objects.all())
    assert [(p.pk, p.user_id) for p in people] == [(person.pk, ada.pk)]
    assert [(a.person_id, a.role.permission) for a in _assignments(new_apps)] == [
        (person.pk, "rescue.judge"),
        (person.pk, "soccer.scorekeeper"),
    ]


def test_grant_holder_linked_by_account_keeps_that_person(old_apps):
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    Person = old_apps.get_model("core", "Person")
    linked = Person.objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="L", email="", user_id=ada.pk
    )
    Person.objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="2", email="ada@example.org"
    )
    _grant(old_apps, t, ada, "soccer.scorekeeper")

    new_apps = _migrate(AFTER)

    (assignment,) = _assignments(new_apps)
    assert assignment.person_id == linked.pk
    assert new_apps.get_model("core", "Person").objects.count() == 2


def test_grant_holder_without_person_gets_new_approved_person(old_apps):
    t = _tournament(old_apps)
    ada = _user(old_apps, "Ada@Example.org", first_name="Ada", last_name="Lovelace")
    _grant(old_apps, t, ada, "onstage.judge")

    new_apps = _migrate(AFTER)

    (person,) = new_apps.get_model("core", "Person").objects.all()
    assert (person.tournament_id, person.user_id, person.status) == (t.pk, ada.pk, "approved")
    assert (person.first_name, person.last_name, person.email) == (
        "Ada",
        "Lovelace",
        "ada@example.org",
    )
    assert [a.person_id for a in _assignments(new_apps)] == [person.pk]


def test_new_person_leaves_out_an_email_another_account_s_person_has(old_apps):
    t = _tournament(old_apps)
    other = _user(old_apps, "other@example.org")
    Person = old_apps.get_model("core", "Person")
    Person.objects.create(
        tournament_id=t.pk, first_name="O", last_name="", email="ada@example.org", user_id=other.pk
    )
    ada = _user(old_apps, "ada@example.org")
    _grant(old_apps, t, ada, "onstage.judge")

    new_apps = _migrate(AFTER)

    person = new_apps.get_model("core", "Person").objects.get(user_id=ada.pk)
    assert (person.email, person.first_name) == ("", "ada")


@pytest.mark.parametrize("status", ["applied", "declined"])
def test_grant_holder_with_declined_or_pending_application_becomes_approved(old_apps, status):
    """A staff grant always wins over an old request: nobody loses a live permission."""
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    person = old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="L", user_id=ada.pk, status=status
    )
    _grant(old_apps, t, ada, "soccer.scorekeeper")

    new_apps = _migrate(AFTER)

    assert new_apps.get_model("core", "Person").objects.get(pk=person.pk).status == "approved"


def test_granted_by_is_kept(old_apps):
    t = _tournament(old_apps)
    host = _user(old_apps, "host@example.org")
    ada = _user(old_apps, "ada@example.org")
    _grant(old_apps, t, ada, "soccer.scorekeeper", granted_by=host)
    _grant(old_apps, t, ada, "soccer.inspector")

    new_apps = _migrate(AFTER)

    assert [(a.role.permission, a.granted_by_id) for a in _assignments(new_apps)] == [
        ("soccer.inspector", None),
        ("soccer.scorekeeper", host.pk),
    ]


def test_every_tournament_gets_its_builtin_roles(old_apps):
    t = _tournament(old_apps)

    new_apps = _migrate(AFTER)

    roles = new_apps.get_model("core", "Role").objects.filter(tournament_id=t.pk)
    permission_roles = {
        r.permission: (r.name, r.sport, r.league_id) for r in roles.exclude(permission="")
    }
    assert permission_roles == {
        key: (role.display_label, role.sport.value, None) for key, role in ROLES.items()
    }
    (referee,) = roles.filter(is_referee=True)
    assert (referee.name, referee.sport, referee.permission, referee.league_id) == (
        "Referee",
        "soccer",
        "",
        None,
    )


def test_excluded_defaults_become_default_role_list(old_apps):
    t = _tournament(old_apps, default_roles_excluded=["soccer.inspector", "gone.key"])
    _tournament(old_apps, "all")

    new_apps = _migrate(AFTER)

    Tournament = new_apps.get_model("core", "Tournament")
    defaults = set(
        Tournament.objects.get(pk=t.pk).default_roles.values_list("permission", flat=True)
    )
    assert defaults == set(ROLES) - {"soccer.inspector"}
    every = Tournament.objects.get(slug="all").default_roles
    assert set(every.values_list("permission", flat=True)) == set(ROLES)
    assert not every.filter(is_referee=True).exists()
    assert "default_roles_excluded" not in {f.name for f in Tournament._meta.fields}


def test_join_link_role_keys_become_roles(old_apps):
    t = _tournament(old_apps)
    JoinLink = old_apps.get_model("core", "JoinLink")
    link = JoinLink.objects.create(
        tournament_id=t.pk, label="Helpers", code="ABCD2345", role_keys=["rescue.judge", "x.y"]
    )
    empty = JoinLink.objects.create(tournament_id=t.pk, label="Referees", code="EFGH6789")

    new_apps = _migrate(AFTER)

    JoinLink = new_apps.get_model("core", "JoinLink")
    roles = JoinLink.objects.get(pk=link.pk).roles.all()
    assert [(r.permission, r.tournament_id) for r in roles] == [("rescue.judge", t.pk)]
    assert not JoinLink.objects.get(pk=empty.pk).roles.exists()


def test_custom_role_named_like_a_builtin_is_renamed_and_keeps_its_holders(old_apps):
    t = _tournament(old_apps)
    VolunteerRole = old_apps.get_model("core", "Role")
    # 0082 names the built-in roles by their code label (soccer.scorekeeper: "Soccer: Referee").
    clash = VolunteerRole.objects.create(tournament_id=t.pk, name="Soccer: Referee")
    referee = VolunteerRole.objects.create(tournament_id=t.pk, name="Referee")
    person = old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="Ada", last_name="L"
    )
    old_apps.get_model("core", "RoleAssignment").objects.create(
        person_id=person.pk, role_id=clash.pk
    )

    new_apps = _migrate(AFTER)

    Role = new_apps.get_model("core", "Role")
    renamed = Role.objects.get(pk=clash.pk)
    assert (renamed.name, renamed.permission) == ("Soccer: Referee (custom)", "")
    assert Role.objects.get(pk=referee.pk).name == "Referee (custom)"
    builtin = Role.objects.get(tournament_id=t.pk, permission="soccer.scorekeeper")
    assert builtin.name == "Soccer: Referee"
    assert [(a.person_id, a.role_id) for a in _assignments(new_apps)] == [(person.pk, clash.pk)]


def test_reviewer_grant_keeps_one_reviewer_row_per_league(old_apps):
    t = _tournament(old_apps)
    League = old_apps.get_model("core", "League")
    maze = League.objects.create(
        tournament_id=t.pk, name="Maze", abbrev="RMZ", order=1, league_type="rescue"
    )
    line = League.objects.create(
        tournament_id=t.pk, name="Line", abbrev="RLN", order=2, league_type="rescue"
    )
    League.objects.create(
        tournament_id=t.pk, name="Open", abbrev="SO", order=3, league_type="soccer"
    )
    ada = _user(old_apps, "ada@example.org")
    old_apps.get_model("documents", "Reviewer").objects.create(user_id=ada.pk, league_id=maze.pk)
    _grant(old_apps, t, ada, "rescue.reviewer")

    new_apps = _migrate(AFTER)

    rows = new_apps.get_model("documents", "Reviewer").objects.values_list("user_id", "league_id")
    assert sorted(rows) == sorted([(ada.pk, maze.pk), (ada.pk, line.pk)])
    (assignment,) = _assignments(new_apps)
    assert assignment.role.permission == "rescue.reviewer"


def test_staff_grant_model_is_gone(old_apps):
    new_apps = _migrate(AFTER)

    with pytest.raises(LookupError):
        new_apps.get_model("core", "StaffGrant")
    assert "role_keys" not in {f.name for f in new_apps.get_model("core", "JoinLink")._meta.fields}


def test_each_tournament_gets_a_summary_audit_entry_with_the_counts(old_apps):
    t = _tournament(old_apps)
    old_apps.get_model("core", "Role").objects.create(tournament_id=t.pk, name="Referee")
    old_apps.get_model("core", "League").objects.create(
        tournament_id=t.pk, name="Maze", abbrev="RMZ", order=1, league_type="rescue"
    )
    bob = _user(old_apps, "bob@example.org")
    old_apps.get_model("core", "Person").objects.create(
        tournament_id=t.pk, first_name="Bob", last_name="B", email=bob.email, status="declined"
    )
    _grant(old_apps, t, bob, "soccer.scorekeeper")  # approves Bob's declined application
    ada = _user(old_apps, "ada@example.org")
    _grant(old_apps, t, ada, "rescue.reviewer")  # a new person, one reviewer row

    new_apps = _migrate(AFTER)

    (entry,) = [
        e
        for e in new_apps.get_model("auditlog", "LogEntry").objects.filter(object_id=t.pk)
        if (e.additional_data or {}).get("migration") == "core.0082_grants_to_roles"
    ]
    assert entry.additional_data["tournament_id"] == t.pk
    assert entry.changes == {
        "custom roles renamed (custom)": ["0", "1"],
        "built-in roles": ["0", str(len(ROLES) + 1)],
        "people approved for a staff grant": ["0", "1"],
        "people added for a staff grant": ["0", "1"],
        "role assignments from staff grants": ["0", "2"],
        "document reviewer rows": ["0", "1"],
    }
