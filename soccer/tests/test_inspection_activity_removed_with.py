"""The Activity page says what a removed inspection was removed with."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test.utils import CaptureQueriesContext

from inspection.models import Inspection, InspectionCondition, InspectionResult
from soccer.tests.audit_helpers import log_entries
from soccer.tests.test_inspection_admin_delete import PARENTS, _admin_delete, _world
from tests.audit_guard import unlogged_writes
from tests.facets import scenario
from tests.helpers import signed_in, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]
DELETE = LogEntry.Action.DELETE
REMOVED = {Inspection, InspectionResult, InspectionCondition}


@pytest.fixture
def superuser(client):
    from core.tests.factories import UserFactory

    return signed_in(UserFactory(is_superuser=True, is_staff=True), client)


def activity(client, tournament, name="activity"):
    return client.get(url(name, tournament))


def removed_lines(page):
    """``(model, action, words)`` of each Activity line, from the rendered rows."""
    return [
        (row["entry"].content_type.model_class(), row["entry"].action, row["removed_with"])
        for row in page.context["rows"]
    ]


def delete_parent(client, kind, world):
    if kind == "team":  # the organizers' own Delete team page
        team = world["team"]
        address = url("team_delete", team)
        return client.post(address)
    return _admin_delete(client, kind, world[kind], "page")


# clause: IN-04.q48-1
# clause: IN-04.q48-2
@pytest.mark.parametrize("kind", ["robot", "team", "match"])
def facet_a_removed_inspection_line_says_what_it_was_removed_with(superuser, league, stage, kind):
    world = _world(league, stage, with_match=kind == "match")
    assert delete_parent(superuser, kind, world).status_code == 302
    for model, pk in [(Inspection, world["record"].pk), *world["rows"]]:
        assert not model.objects.filter(pk=pk).exists()
        entry = deleted_entries(model, pk).get()  # still exactly one entry per removed row
        assert entry.additional_data["removed_with"] == kind
    if kind == "team":  # the robot's own entry is unmarked
        robot = deleted_entries(PARENTS["robot"], world["robot"].pk).get()
        assert "removed_with" not in robot.additional_data
    page = activity(superuser, league.tournament)
    assert page.status_code == 200
    words = f"removed with the {kind}"
    # The measurement and condition go with their inspection: their entries say the same.
    expected = {Inspection: words, InspectionResult: words, InspectionCondition: words}
    lines = removed_lines(page)
    shown = {model: said for model, action, said in lines if action == DELETE and said}
    assert shown == expected
    assert all(said == "" for model, _a, said in lines if model not in REMOVED)
    html = page.content.decode()
    assert html.count(f'<span class="small text-muted text-nowrap">{words}</span>') == len(expected)
    # The deleted robot, team or match itself is not marked.
    assert (PARENTS[kind], DELETE, "") in lines


# clause: IN-04.q48-3
def facet_entries_without_a_cause_look_as_before_and_the_csv_is_unchanged(superuser, league, stage):
    world = _world(league, stage, with_match=False)
    page = activity(superuser, league.tournament)
    assert all(said == "" for _m, _a, said in removed_lines(page))
    assert "removed with the" not in page.content.decode()

    assert delete_parent(superuser, "robot", world).status_code == 302
    response = activity(superuser, league.tournament, "activity_csv")
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    assert rows[0][-2:] == ["source", "event"]  # no details/context column to carry it
    assert not any("removed with" in cell for row in rows for cell in row)


# clause: IN-04.q48-4
def facet_the_words_cost_no_extra_query(superuser, league, stage):
    world = _world(league, stage, with_match=False)
    assert delete_parent(superuser, "robot", world).status_code == 302
    activity(superuser, league.tournament)  # warm the per-request caches
    with CaptureQueriesContext(connection) as marked:
        page = activity(superuser, league.tournament)
    assert sum(1 for _m, _a, said in removed_lines(page) if said) == len(REMOVED)
    # The same entries without the cause: the page needs exactly as many queries.
    entries = LogEntry.objects.filter(additional_data__has_key="removed_with")
    with unlogged_writes("test data: the same entries without their removal cause"):
        for entry in entries:
            entry.additional_data.pop("removed_with")
            entry.save(update_fields=["additional_data"])
    with CaptureQueriesContext(connection) as plain:
        page = activity(superuser, league.tournament)
    assert not any(said for _m, _a, said in removed_lines(page))
    assert len(marked.captured_queries) == len(plain.captured_queries)


def deleted_entries(model, pk):
    return log_entries(model, DELETE, pk=pk)


test_scenarios = scenario("stage", "superuser")
