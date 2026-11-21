"""0084-0085: an offer to referee becomes a Referee wish and ``Person.wants_referee`` goes."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0083_drop_staff_grant")]
AFTER = [("core", "0085_remove_person_wants_referee")]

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


def _person(apps, name, *, wants_referee, wishes=()):
    tournament, _ = apps.get_model("core", "Tournament").objects.get_or_create(
        slug="t",
        defaults={
            "name": "t",
            "region": "germany",
            "start_date": "2026-01-01",
            "end_date": "2026-01-02",
        },
    )
    return apps.get_model("core", "Person").objects.create(
        tournament=tournament,
        first_name=name,
        wants_referee=wants_referee,
        preferred_roles=[
            {"rank": rank, "role_name": role, "league": league}
            for rank, (role, league) in enumerate(wishes, start=1)
        ],
    )


def test_an_offer_to_referee_becomes_a_referee_wish(old_apps):
    named = _person(old_apps, "named", wants_referee=True, wishes=[("Referee", "SIR")])
    unnamed = _person(old_apps, "unnamed", wants_referee=True, wishes=[("Desk", None)])
    # A request with league picks and no offer to referee keeps them, as Volunteer wishes.
    no_offer = _person(
        old_apps, "no offer", wants_referee=False, wishes=[("Desk", None), ("Referee", "SIR")]
    )

    new_apps = _migrate(AFTER)
    Person = new_apps.get_model("core", "Person")

    assert Person.objects.get(pk=named.pk).preferred_roles == [
        {"rank": 1, "role_name": "Referee", "league": "SIR"}
    ]
    assert Person.objects.get(pk=unnamed.pk).preferred_roles == [
        {"rank": 1, "role_name": "Desk", "league": None},
        {"rank": 2, "role_name": "Referee", "league": None},
    ]
    assert Person.objects.get(pk=no_offer.pk).preferred_roles == [
        {"rank": 1, "role_name": "Desk", "league": None},
        {"rank": 2, "role_name": "Volunteer", "league": "SIR"},
    ]
    assert "wants_referee" not in {field.name for field in Person._meta.get_fields()}


def test_the_tournament_gets_a_summary_audit_entry_with_the_counts(old_apps):
    _person(old_apps, "offer", wants_referee=True)
    _person(old_apps, "named", wants_referee=True, wishes=[("Referee", "SIR")])  # unchanged
    no_offer = _person(old_apps, "no offer", wants_referee=False, wishes=[("Referee", "SIR")])

    new_apps = _migrate(AFTER)

    (entry,) = [
        e
        for e in new_apps.get_model("auditlog", "LogEntry").objects.all()
        if (e.additional_data or {}).get("migration") == "core.0084_referee_offer_to_wishes"
    ]
    assert entry.object_id == no_offer.tournament_id
    assert entry.changes == {
        "referee offers without a Referee wish": ["1", "0"],
        "Referee wishes without an offer": ["1", "0"],
    }
