"""0070-0072: every referee hangs on its human's one Person (by account, then e-mail, else a new
approved one); its notes move there, its parked sign-in roles become role assignments and the
referee gets the tournament's referee role."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("soccer", "0069_drop_inspection_models"), ("core", "0083_drop_staff_grant")]
AFTER = [("soccer", "0072_referee_drop_identity")]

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


def _user(apps, email, **extra):
    return apps.get_model("core", "User").objects.create(email=email, **extra)


def _person(apps, tournament, **fields):
    return apps.get_model("core", "Person").objects.create(
        tournament_id=tournament.pk, **{"first_name": "Ada", "last_name": "L", **fields}
    )


def _referee(apps, tournament, **fields):
    return apps.get_model("soccer", "Referee").objects.create(
        tournament_id=tournament.pk, **{"first_name": "Rita", "last_name": "Ref", **fields}
    )


def _role(apps, tournament, **fields):
    return apps.get_model("core", "Role").objects.create(tournament_id=tournament.pk, **fields)


def _person_of(apps, referee):
    return (
        apps.get_model("soccer", "Referee")
        .objects.select_related("person")
        .get(pk=referee.pk)
        .person
    )


def _roles_of(apps, person):
    return sorted(
        apps.get_model("core", "RoleAssignment")
        .objects.filter(person_id=person.pk)
        .values_list("role__name", flat=True)
    )


@pytest.mark.parametrize("linked", [True, False])
def test_referee_and_volunteer_of_one_user_share_one_person(old_apps, linked):
    """Review Focus 3: the volunteer (linked, or by an e-mail differing only in case) and the
    referee of one account end up as one Person."""
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    person = _person(
        old_apps, t, email="Ada@Example.org", user_id=ada.pk if linked else None, notes=""
    )
    referee = _referee(old_apps, t, user_id=ada.pk, login_email="ADA@example.org")

    new_apps = _migrate(AFTER)

    (only,) = new_apps.get_model("core", "Person").objects.all()
    assert (only.pk, only.user_id, only.status) == (person.pk, ada.pk, "approved")
    assert _person_of(new_apps, referee).pk == person.pk
    assert _roles_of(new_apps, person) == ["Referee"]


def test_referee_with_login_email_only_gets_person_with_that_email(old_apps):
    t = _tournament(old_apps)
    referee = _referee(
        old_apps, t, first_name="Bob", last_name="Whistle", login_email="Bob@Example.org"
    )

    new_apps = _migrate(AFTER)

    person = _person_of(new_apps, referee)
    assert (person.tournament_id, person.first_name, person.last_name) == (t.pk, "Bob", "Whistle")
    assert (person.email, person.user_id, person.status) == ("bob@example.org", None, "approved")
    assert _roles_of(new_apps, person) == ["Referee"]


def test_referee_of_an_account_matches_the_person_with_the_account_s_email(old_apps):
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    person = _person(old_apps, t, email="ADA@example.org")
    referee = _referee(old_apps, t, user_id=ada.pk)

    new_apps = _migrate(AFTER)

    assert _person_of(new_apps, referee).pk == person.pk
    assert new_apps.get_model("core", "Person").objects.get().user_id == ada.pk


def test_referee_without_email_gets_its_own_person(old_apps):
    t = _tournament(old_apps)
    first = _referee(old_apps, t, first_name="Ann", last_name="One")
    second = _referee(old_apps, t, first_name="Ben", last_name="Two")

    new_apps = _migrate(AFTER)

    people = [_person_of(new_apps, first), _person_of(new_apps, second)]
    assert [(p.first_name, p.email, p.user_id) for p in people] == [
        ("Ann", "", None),
        ("Ben", "", None),
    ]
    assert people[0].pk != people[1].pk


def test_an_email_another_account_s_person_has_is_left_out(old_apps):
    t = _tournament(old_apps)
    other = _user(old_apps, "other@example.org")
    taken = _person(old_apps, t, email="ada@example.org", user_id=other.pk)
    ada = _user(old_apps, "ada@example.org")
    referee = _referee(old_apps, t, user_id=ada.pk, login_email="ada@example.org")

    new_apps = _migrate(AFTER)

    person = _person_of(new_apps, referee)
    assert person.pk != taken.pk
    assert (person.user_id, person.email, person.first_name) == (ada.pk, "", "Rita")


def test_login_roles_become_assignments_on_the_person(old_apps):
    """A referee still waiting for their first sign-in: ``null`` means the tournament's default
    roles (committee roles left out, as the sign-in link did), a list means those roles."""
    t = _tournament(old_apps)
    scorekeeper = _role(
        old_apps, t, name="Soccer: Scorekeeper", sport="soccer", permission="soccer.scorekeeper"
    )
    committee = _role(
        old_apps, t, name="Soccer committee", sport="soccer", permission="soccer.committee"
    )
    _role(old_apps, t, name="Referee", sport="soccer", is_referee=True)
    t.default_roles.set([scorekeeper, committee])
    defaults = _referee(old_apps, t, login_email="d@example.org", login_roles=None)
    chosen = _referee(
        old_apps,
        t,
        login_email="c@example.org",
        login_roles=["soccer.committee", "rescue.judge", "unknown.key"],
    )

    new_apps = _migrate(AFTER)

    assert _roles_of(new_apps, _person_of(new_apps, defaults)) == [
        "Referee",
        "Soccer: Scorekeeper",
    ]
    assert _roles_of(new_apps, _person_of(new_apps, chosen)) == [
        "Referee",
        "Rescue judge",
        "Soccer committee",
    ]
    assert new_apps.get_model("core", "Role").objects.filter(is_referee=True).count() == 1


def test_a_linked_referee_s_login_roles_were_given_at_sign_in_already(old_apps):
    """Roles taken back after the sign-in link do not come back."""
    t = _tournament(old_apps)
    scorekeeper = _role(
        old_apps, t, name="Soccer: Scorekeeper", sport="soccer", permission="soccer.scorekeeper"
    )
    t.default_roles.set([scorekeeper])
    ada = _user(old_apps, "ada@example.org")
    referee = _referee(old_apps, t, user_id=ada.pk, login_email="ada@example.org")

    new_apps = _migrate(AFTER)

    assert _roles_of(new_apps, _person_of(new_apps, referee)) == ["Referee"]


def test_inactive_referee_gets_no_referee_role(old_apps):
    t = _tournament(old_apps)
    referee = _referee(old_apps, t, active=False)

    new_apps = _migrate(AFTER)

    assert _roles_of(new_apps, _person_of(new_apps, referee)) == []


def test_referee_notes_move_to_person_notes(old_apps):
    t = _tournament(old_apps)
    _person(old_apps, t, email="ada@example.org", notes="Speaks French")
    matched = _referee(old_apps, t, login_email="ada@example.org", notes="Bring a whistle")
    alone = _referee(old_apps, t, notes="Arrives Friday")

    new_apps = _migrate(AFTER)

    assert _person_of(new_apps, matched).notes == "Speaks French\n\nBring a whistle"
    assert _person_of(new_apps, alone).notes == "Arrives Friday"


@pytest.mark.parametrize("status", ["applied", "declined"])
def test_existing_referee_makes_matched_person_approved(old_apps, status):
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    person = _person(old_apps, t, user_id=ada.pk, status=status)
    referee = _referee(old_apps, t, user_id=ada.pk)

    new_apps = _migrate(AFTER)

    matched = _person_of(new_apps, referee)
    assert (matched.pk, matched.status) == (person.pk, "approved")
    assert matched.decided_at is not None


def test_reviewer_role_of_a_now_linked_person_gets_its_reviewer_rows(old_apps):
    """A person who held the soccer reviewer role without an account gets the referee's account,
    so their reviewer rows appear as the sign-in path would have made them."""
    t = _tournament(old_apps)
    league = old_apps.get_model("core", "League").objects.create(
        tournament_id=t.pk, name="Open", abbrev="O", league_type="soccer", order=1
    )
    reviewer = _role(
        old_apps, t, name="Soccer: Document reviewer", sport="soccer", permission="soccer.reviewer"
    )
    ada = _user(old_apps, "ada@example.org")
    person = _person(old_apps, t, email="ada@example.org")
    old_apps.get_model("core", "RoleAssignment").objects.create(
        person_id=person.pk, role_id=reviewer.pk
    )
    _referee(old_apps, t, user_id=ada.pk)

    new_apps = _migrate(AFTER)

    rows = new_apps.get_model("documents", "Reviewer").objects.values_list("user_id", "league_id")
    assert list(rows) == [(ada.pk, league.pk)]


def test_each_tournament_gets_a_summary_audit_entry_with_the_counts(old_apps):
    t = _tournament(old_apps)
    league = old_apps.get_model("core", "League").objects.create(
        tournament_id=t.pk, name="Open", abbrev="O", league_type="soccer", order=1
    )
    reviewer = _role(
        old_apps, t, name="Soccer: Document reviewer", sport="soccer", permission="soccer.reviewer"
    )
    ada = _user(old_apps, "ada@example.org")
    applicant = _person(old_apps, t, email="ada@example.org", status="applied")
    old_apps.get_model("core", "RoleAssignment").objects.create(
        person_id=applicant.pk, role_id=reviewer.pk
    )
    # Ada's application is approved and linked; her reviewer role gets its reviewer row.
    _referee(old_apps, t, user_id=ada.pk)
    # A new person, the referee role plus the parked scorekeeper role (created now).
    _referee(old_apps, t, login_email="rita@example.org", login_roles=["soccer.scorekeeper"])

    new_apps = _migrate(AFTER)

    (entry,) = [
        e
        for e in new_apps.get_model("auditlog", "LogEntry").objects.filter(object_id=t.pk)
        if (e.additional_data or {}).get("migration") == "soccer.0071_referee_person_backfill"
    ]
    assert entry.changes == {
        "referees without a person": ["2", "0"],
        "people approved as referees": ["0", "1"],
        "people added for referees": ["0", "1"],
        "role assignments for referees": ["0", "3"],
        "roles created for referees": ["0", "2"],
        "document reviewer rows": ["0", "1"],
    }
    assert new_apps.get_model("documents", "Reviewer").objects.get().league_id == league.pk


def test_a_referee_waiting_for_sign_in_matches_the_person_of_the_account_with_its_email(
    old_apps,
):
    """M4: the person's own e-mail differs from their account's; the referee's ``login_email``
    is the account's, so the referee joins that person instead of making a second one."""
    t = _tournament(old_apps)
    ada = _user(old_apps, "ada@example.org")
    person = _person(old_apps, t, email="ada.old@example.org", user_id=ada.pk)
    referee = _referee(old_apps, t, login_email="ADA@example.org")

    new_apps = _migrate(AFTER)

    (only,) = new_apps.get_model("core", "Person").objects.all()
    assert (only.pk, only.user_id, only.email) == (person.pk, ada.pk, "ada.old@example.org")
    assert _person_of(new_apps, referee).pk == person.pk
