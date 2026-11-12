"""The results-entry field filter lists tables in number order."""

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory

pytestmark = pytest.mark.django_db


def test_field_filter_lists_tables_in_natural_number_order(scorer_client, stage):
    tournament = stage.league.tournament
    for number in (10, 2, 1):
        FieldFactory(tournament=tournament, name=f"Table {number}", short_name=f"T{number}")
    url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    response = scorer_client.get(url)
    assert response.status_code == 200
    assert [f.name for f in response.context["fields"]] == ["Table 1", "Table 2", "Table 10"]
