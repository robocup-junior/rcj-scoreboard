"""The results-entry field filter lists tables in number order."""

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory
from tests.facets import facet

pytestmark = pytest.mark.django_db


def facet_field_filter_lists_tables_in_natural_number_order(scorer_client, stage):
    tournament = stage.league.tournament
    for number in (10, 2, 1):
        FieldFactory(tournament=tournament, name=f"Table {number}", short_name=f"T{number}")
    url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    response = scorer_client.get(url)
    assert response.status_code == 200
    assert [name for _pk, name in response.context["field_pick"]] == [
        "Table 1",
        "Table 2",
        "Table 10",
    ]


def facet_several_tables_can_be_picked(scorer_client, stage):
    tournament = stage.league.tournament
    tables = [FieldFactory(tournament=tournament, name=f"Table {n}") for n in (1, 2, 3)]
    url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    response = scorer_client.get(url, {"field": [tables[0].pk, tables[2].pk]})
    assert response.status_code == 200
    assert response.context["filter_field_ids"] == [tables[0].pk, tables[2].pk]
    html = response.content.decode()
    assert "data-pl-popover" in html and 'name="field"' in html


@pytest.mark.django_db
def test_scenarios(request, stage):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, stage) as get:  # field_filter_lists_tables_in_natural_number_order
        facet_field_filter_lists_tables_in_natural_number_order(
            scorer_client=get("scorer_client"), stage=stage
        )
    with facet(request, stage) as get:  # several_tables_can_be_picked
        facet_several_tables_can_be_picked(scorer_client=get("scorer_client"), stage=stage)
