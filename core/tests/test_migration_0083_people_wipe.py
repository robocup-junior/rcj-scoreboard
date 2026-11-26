"""core 0083_people starts the people tables fresh: it deletes the old people rows instead of
copying them, including old referees and their match assignments, so soccer 0070 can then give
every referee row its NOT NULL ``person``. core 0084 gives the tournaments it kept their
built-in roles."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0082_builtin_field_types"),
    ("documents", "0001_initial"),
    ("soccer", "0069_drop_inspection_models"),
]
PEOPLE = [("core", "0084_builtin_roles_for_existing_tournaments"), ("soccer", "0070_people")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    yield _migrate(BEFORE)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def test_old_people_rows_are_deleted_and_the_migration_goes_through(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    tournament = Tournament.objects.create(
        name="T", slug="t", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    user = old_apps.get_model("core", "User").objects.create(username="ada")
    old_apps.get_model("core", "StaffGrant").objects.create(
        tournament=tournament, user=user, role="host"
    )
    referee = old_apps.get_model("soccer", "Referee").objects.create(
        tournament=tournament, first_name="Ada", last_name="Ref"
    )
    old_apps.get_model("soccer", "RefereeAvailability").objects.create(
        referee=referee, starts_at="2026-01-01T08:00Z", ends_at="2026-01-01T18:00Z"
    )
    league = old_apps.get_model("core", "League").objects.create(
        tournament=tournament, name="Soccer", league_type="soccer", order=1
    )
    stage = old_apps.get_model("core", "Stage").objects.create(
        league=league, name="Groups", order=1
    )
    match = old_apps.get_model("soccer", "Match").objects.create(stage=stage, number=1, sequence=1)
    # MatchReferee protects its referee, so it has to go first.
    old_apps.get_model("soccer", "MatchReferee").objects.create(match=match, referee=referee)
    # Deleting rows other tables point at leaves deferred checks that Postgres must run before
    # the migration alters these tables.
    role = old_apps.get_model("core", "VolunteerRole").objects.create(
        tournament=tournament, name="Runner"
    )
    for n in range(3):
        old_apps.get_model("core", "Volunteer").objects.create(
            tournament=tournament, first_name="Vol", last_name=str(n)
        )
    volunteer = old_apps.get_model("core", "Volunteer").objects.last()
    old_apps.get_model("core", "VolunteerAssignment").objects.create(volunteer=volunteer, role=role)
    request = old_apps.get_model("core", "VolunteerRequest").objects.create(
        tournament=tournament, user=user, first_name="Ada", last_name="Lovelace"
    )
    request.leagues.add(league)
    reviewer_row = old_apps.get_model("documents", "Reviewer").objects.create(
        user=user, league=league
    )
    team = old_apps.get_model("core", "Team").objects.create(league=league, name="Bots")
    document = old_apps.get_model("documents", "Document").objects.create(
        tournament=tournament, league=league, name="Poster"
    )
    block = old_apps.get_model("documents", "ReviewBlock").objects.create(
        document=document, client_key="b1", title="Poster"
    )
    old_apps.get_model("documents", "ReviewAssignment").objects.create(
        reviewer=reviewer_row, review_block=block, team=team
    )
    submission = old_apps.get_model("documents", "Submission").objects.create(
        document=document, team=team
    )
    review = old_apps.get_model("documents", "Review").objects.create(
        reviewer=user, submission=submission, submitted_at="2026-01-01T10:00Z"
    )
    # Role settings are tournament setup, not people: they carry over to the new roles.
    tournament.default_roles_excluded = ["soccer.inspector"]
    tournament.save(update_fields=["default_roles_excluded"])
    JoinLink = old_apps.get_model("core", "JoinLink")
    JoinLink.objects.create(
        tournament=tournament, label="Judges", code="judges01", role_keys=["rescue.judge"]
    )
    JoinLink.objects.create(
        tournament=tournament,
        label="Soccer",
        code="soccer01",
        role_keys=["soccer.inspector"],
        auto_approve=True,
    )
    JoinLink.objects.create(
        tournament=tournament,
        label="Scorers",
        code="scorer01",
        role_keys=["soccer.scorekeeper"],
        auto_approve=True,
    )
    JoinLink.objects.create(
        tournament=tournament, label="Open", code="open0001", role_keys=[], auto_approve=True
    )

    new_apps = _migrate(PEOPLE)

    assert new_apps.get_model("soccer", "Referee").objects.count() == 0
    assert new_apps.get_model("soccer", "RefereeAvailability").objects.count() == 0
    assert new_apps.get_model("soccer", "MatchReferee").objects.count() == 0
    assert new_apps.get_model("soccer", "Match").objects.filter(pk=match.pk).exists()
    assert new_apps.get_model("core", "Tournament").objects.filter(pk=tournament.pk).exists()
    assert new_apps.get_model("documents", "Reviewer").objects.count() == 0
    # The assignment went with its reviewer, so the review no longer counts until reassigned.
    kept_review = new_apps.get_model("documents", "Review").objects.get(pk=review.pk)
    assert kept_review.unassigned_at is not None
    with connection.cursor() as cursor:
        assert "core_staffgrant" not in connection.introspection.table_names(cursor)

    roles = new_apps.get_model("core", "Role").objects.filter(tournament_id=tournament.pk)
    assert roles.filter(is_referee=True, league=None).count() == 1
    assert roles.filter(permission="soccer.committee").exists()
    kept = new_apps.get_model("core", "Tournament").objects.get(pk=tournament.pk)
    assert kept.default_roles.exists()
    assert not kept.default_roles.filter(is_referee=True).exists()
    assert not kept.default_roles.filter(permission="soccer.committee").exists()
    assert not kept.default_roles.filter(permission="soccer.inspector").exists()
    assert kept.default_roles.filter(permission="rescue.judge").exists()
    links = new_apps.get_model("core", "JoinLink").objects
    judges = links.get(label="Judges")
    assert [r.permission for r in judges.roles.all()] == ["rescue.judge"]
    # A soccer link enlisted referees; a link without keys waited, and still does.
    soccer = links.get(label="Soccer").roles.all()
    assert sorted((r.permission, r.is_referee) for r in soccer) == [
        ("", True),
        ("soccer.inspector", False),
    ]
    assert not links.get(label="Open").roles.exists()
    # soccer.scorekeeper is gone, but the link enlisted referees and approved at once.
    assert [r.is_referee for r in links.get(label="Scorers").roles.all()] == [True]

    if connection.vendor == "postgresql":
        # A saved audience naming an old volunteer id must not reach a new person.
        person = new_apps.get_model("core", "Person").objects.create(
            tournament_id=tournament.pk, first_name="New", last_name="Person"
        )
        assert person.pk > volunteer.pk
