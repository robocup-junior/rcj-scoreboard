"""The Activity page says what a removed inspection was removed with."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from inspection.models import Inspection, InspectionCondition, InspectionResult
from soccer.tests.test_inspection_admin_delete import PARENTS, _admin_delete, _world
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]
DELETE = LogEntry.Action.DELETE
REMOVED = {Inspection, InspectionResult, InspectionCondition}


@pytest.fixture
def superuser(client):
    from core.tests.factories import UserFactory

    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    return client


def activity(client, tournament, name="activity"):
    return client.get(reverse(f"tournament:{name}", kwargs={"slug": tournament.slug}))


def removed_lines(page):
    """``(model, action, words)`` of each Activity line, from the rendered rows."""
    return [
        (row["entry"].content_type.model_class(), row["entry"].action, row["removed_with"])
        for row in page.context["rows"]
    ]


def delete_parent(client, kind, world):
    if kind == "team":  # the organizers' own Delete team page
        team = world["team"]
        url = reverse(
            "tournament:team_delete",
            kwargs={
                "slug": team.league.tournament.slug,
                "abbrev": team.league.abbrev,
                "pk": team.pk,
            },
        )
        return client.post(url)
    return _admin_delete(client, kind, world[kind], "page")


# clause: IN-04.q48-1
# clause: IN-04.q48-2
def facet_a_removed_inspection_line_says_what_it_was_removed_with(superuser, league, stage, kind):
    world = _world(league, stage, with_match=kind == "match")
    assert delete_parent(superuser, kind, world).status_code == 302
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
    return LogEntry.objects.filter(
        content_type__app_label=model._meta.app_label,
        content_type__model=model._meta.model_name,
        object_pk=str(pk),
        action=DELETE,
    )


# clause: IN-04.q58-1
# clause: IN-04.q58-2
def facet_deleting_a_team_stores_and_shows_the_team_for_the_inspection_and_its_lines(
    superuser, league, stage
):
    world = _world(league, stage, with_match=False)
    record = world["record"]
    rows = [(Inspection, record.pk), *world["rows"]]
    assert delete_parent(superuser, "team", world).status_code == 302
    for model, pk in rows:
        assert not model.objects.filter(pk=pk).exists()
        entry = deleted_entries(model, pk).get()  # still exactly one entry per removed row
        assert entry.additional_data["removed_with"] == "team"
    robot = deleted_entries(PARENTS["robot"], world["robot"].pk).get()
    assert "removed_with" not in robot.additional_data  # the robot's own entry is unmarked

    page = activity(superuser, league.tournament)
    shown = {
        (row["entry"].content_type.model_class(), int(row["entry"].object_pk)): row["removed_with"]
        for row in page.context["rows"]
        if row["entry"].action == DELETE
    }
    assert {key: shown[key] for key in rows} == dict.fromkeys(rows, "removed with the team")
    html = page.content.decode()
    assert (
        html.count('<span class="small text-muted text-nowrap">removed with the team</span>') == 3
    )
    assert "removed with the robot" not in html


def facet_the_removed_with_note_stays_on_one_line(superuser, league, stage):
    """The grey note does not wrap (user, 28 Nov): it carries ``text-nowrap``."""
    world = _world(league, stage, with_match=False)
    assert delete_parent(superuser, "robot", world).status_code == 302
    html = activity(superuser, league.tournament).content.decode()
    assert (
        html.count('<span class="small text-muted text-nowrap">removed with the robot</span>') == 3
    )
    assert '<span class="small text-muted">removed with' not in html


@pytest.mark.django_db
def test_scenarios(request, league, stage, superuser):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    for p0 in cases("kind", ["robot", "team", "match"]):
        with facet(
            request, league, stage, superuser
        ):  # a_removed_inspection_line_says_what_it_was_removed_with
            facet_a_removed_inspection_line_says_what_it_was_removed_with(
                superuser=superuser, league=league, stage=stage, **p0
            )
    with facet(
        request, league, stage, superuser
    ):  # entries_without_a_cause_look_as_before_and_the_csv_is_unchanged
        facet_entries_without_a_cause_look_as_before_and_the_csv_is_unchanged(
            superuser=superuser, league=league, stage=stage
        )
    with facet(request, league, stage, superuser):  # the_words_cost_no_extra_query
        facet_the_words_cost_no_extra_query(superuser=superuser, league=league, stage=stage)
    with facet(
        request, league, stage, superuser
    ):  # deleting_a_team_stores_and_shows_the_team_for_the_inspection_and_its_lines
        facet_deleting_a_team_stores_and_shows_the_team_for_the_inspection_and_its_lines(
            superuser=superuser, league=league, stage=stage
        )
    with facet(request, league, stage, superuser):  # the_removed_with_note_stays_on_one_line
        facet_the_removed_with_note_stays_on_one_line(
            superuser=superuser, league=league, stage=stage
        )
