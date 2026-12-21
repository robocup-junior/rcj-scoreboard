"""``0010_onsite`` reverses and applies again on a database that has rows."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import PersonFactory


@pytest.mark.django_db(transaction=True)
def test_the_round_trip_keeps_rows_and_the_archive_trigger_still_clears_dietary_data(tournament):
    """Reverse 0010 and apply it again with a person in the table (a real schema change)."""
    person = PersonFactory(tournament=tournament, dietary=["vegan"], dietary_note="No nuts")
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("core", "0009_volunteer_consent")])
    finally:
        MigrationExecutor(connection).migrate(latest)

    person.refresh_from_db()
    assert (person.dietary, person.dietary_note) == ([], "")  # the columns start empty again
    person.dietary, person.dietary_note = ["vegan"], "No nuts"
    person.save()
    tournament.is_archived = True
    tournament.save()
    person.refresh_from_db()
    assert (person.dietary, person.dietary_note) == ([], "")
