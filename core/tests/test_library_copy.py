"""The "Copy" row action of the site template libraries (documents Templates, inspection
Checklists, interview Templates, Rescue rule sets): a new library row "Copy of <name>" with
everything the original has, linked to nothing, independent of it, and only for site admins."""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from django.urls import reverse

from core.web.library_copy import library_copy_name, update_plan_text
from documents.library import FIELDS as DOCUMENT_FIELDS
from documents.models import DocumentType
from documents.tests.factories import ensure_site_library
from documents.types import copy_to_tournament as copy_type_to_tournament
from inspection.checklists import copy_row_fields
from inspection.library import import_bundled as import_checklists
from inspection.models import ChecklistTemplate
from inspection.templates_lib import copy_to_tournament as copy_checklist_to_tournament
from interviews.models import InterviewTemplate
from interviews.templates_lib import TEMPLATE_FIELDS as INTERVIEW_FIELDS
from interviews.tests.factories import InterviewTemplateFactory
from rescue.rules import library as rescue_library
from rescue.rules.models import RescueRuleSet

pytestmark = pytest.mark.django_db


@dataclass
class Library:
    """What a test needs to know about one library."""

    model: type
    make: Callable  # () -> a site library row with content
    tournament_copy: Callable  # (row, tournament) -> the tournament's copy of it
    snapshot: Callable  # row -> everything a copy must carry (not its name)
    change: Callable  # row -> edits the row in place and saves
    list_route: str
    copy_route: str
    edit_route: str


def _documents_make():
    ensure_site_library()
    return DocumentType.objects.get(tournament__isnull=True, name="Poster (PDF upload)")


def _documents_snapshot(row):
    return {f: getattr(row, f) for f in DOCUMENT_FIELDS if f != "name"}


def _documents_change(row):
    row.description = "<p>Changed</p>"
    row.blocks = [{**row.blocks[0], "title": "Changed"}]
    row.rubric = [*row.rubric, {"title": "Added"}]
    row.save()


def _checklist_make():
    import_checklists()
    row = ChecklistTemplate.objects.get(tournament__isnull=True, name="Rescue Line")
    row.team_photo = True
    row.photo_slots = [{"key": "front", "label": "Front", "required": True}]
    row.save()
    return row


def _checklist_snapshot(row):
    return {
        **{k: v for k, v in copy_row_fields(row).items() if k != "template_key"},
        "sport": row.sport,
        "items": [item.as_dict() for item in row.items.order_by("position")],
    }


def _checklist_change(row):
    row.items.order_by("position").first().delete()
    row.photo_slots = []
    row.team_photo = False
    row.save()


def _interview_snapshot(row):
    return {f: getattr(row, f) for f in INTERVIEW_FIELDS if f != "name"}


def _interview_change(row):
    row.description = "Changed"
    row.rubric = row.rubric[:1]
    row.save()


def _rules_make():
    rescue_library.load_bundled(only="Rescue Simulation 2027")
    return RescueRuleSet.objects.get(tournament__isnull=True, name="Rescue Simulation 2027")


def _rules_snapshot(row):
    return {f: getattr(row, f) for f in rescue_library.COPY_FIELDS}


def _rules_change(row):
    row.notes = "Changed"
    row.definition = {**row.definition, "name": "Changed"}
    row.save()


LIBRARIES = {
    "documents": Library(
        model=DocumentType,
        make=_documents_make,
        tournament_copy=lambda row, tournament: copy_type_to_tournament([row], tournament)[0],
        snapshot=_documents_snapshot,
        change=_documents_change,
        list_route="documents:types",
        copy_route="documents:type_copy",
        edit_route="documents:type_edit",
    ),
    "inspection": Library(
        model=ChecklistTemplate,
        make=_checklist_make,
        tournament_copy=lambda row, tournament: copy_checklist_to_tournament([row], tournament)[0],
        snapshot=_checklist_snapshot,
        change=_checklist_change,
        list_route="inspection:library",
        copy_route="inspection:library_copy",
        edit_route="inspection:library_edit",
    ),
    "interviews": Library(
        model=InterviewTemplate,
        make=lambda: InterviewTemplateFactory(tournament=None, name="Team interview"),
        tournament_copy=lambda row, tournament: InterviewTemplateFactory(
            tournament=tournament, source=row, name=row.name
        ),
        snapshot=_interview_snapshot,
        change=_interview_change,
        list_route="interviews:library",
        copy_route="interviews:library_copy",
        edit_route="interviews:library_edit",
    ),
    "rescue_rules": Library(
        model=RescueRuleSet,
        make=_rules_make,
        tournament_copy=lambda row, tournament: rescue_library.copy_one(row, tournament),
        snapshot=_rules_snapshot,
        change=_rules_change,
        list_route="rescue_rules:library",
        copy_route="rescue_rules:library_copy",
        edit_route="rescue_rules:library_edit",
    ),
}


@pytest.fixture(params=LIBRARIES)
def library(request):
    return LIBRARIES[request.param]


def _site_rows(library):
    return library.model.objects.filter(tournament__isnull=True)


def _copies(library):
    return _site_rows(library).filter(name__startswith="Copy of")


def _copy(client, library, row):
    return client.post(reverse(library.copy_route, kwargs={"pk": row.pk}))


def test_the_copy_row_action(admin_client, client_for, tournament, library):
    row = library.make()
    before = library.snapshot(row)
    total = _site_rows(library).count()
    copy_url = reverse(library.copy_route, kwargs={"pk": row.pk})

    # The library page offers it on every row; it is POST only.
    html = admin_client.get(reverse(library.list_route)).content.decode()
    assert f'action="{copy_url}"' in html
    assert "csrfmiddlewaretoken" in html
    assert admin_client.get(copy_url).status_code == 405

    # It makes a new library row and opens its editor.
    response = _copy(admin_client, library, row)
    copy = _copies(library).get()
    assert _site_rows(library).count() == total + 1
    assert response.status_code == 302
    assert response.url == reverse(library.edit_route, kwargs={"pk": copy.pk})
    assert copy.name == f"Copy of {row.name}"
    assert copy.source_id is None
    assert library.snapshot(copy) == before
    assert library.snapshot(row) == before

    # Each further copy gets its own free name.
    for _ in range(2):
        _copy(admin_client, library, row)
    names = set(_copies(library).values_list("name", flat=True))
    assert names == {f"Copy of {row.name}", f"Copy of {row.name} (2)", f"Copy of {row.name} (3)"}

    # Editing the copy never changes the original, and the other way round.
    library.change(copy)
    row.refresh_from_db()
    assert library.snapshot(row) == before
    copy_state = library.snapshot(copy)
    library.change(row)
    copy.refresh_from_db()
    assert library.snapshot(copy) == copy_state

    # A tournament copy is not a copy of the library copy, and only a library row can be copied.
    mine = library.tournament_copy(row, tournament)
    mine.refresh_from_db()
    assert mine.source_id == row.pk
    assert not copy.copies.exists()
    assert list(row.copies.all()) == [mine]
    total = library.model.objects.count()
    assert _copy(admin_client, library, mine).status_code == 404
    assert library.model.objects.count() == total

    # Only a site admin copies.
    assert client_for("host").post(copy_url).status_code == 403
    assert client_for("anon").post(copy_url).status_code == 302
    assert library.model.objects.count() == total


@pytest.mark.sweep
def test_the_name_is_free_whatever_its_case_and_fits_the_column():
    assert library_copy_name(["copy of x"], "x", 120) == "Copy of x (2)"
    long = "y" * 120
    name = library_copy_name([], long, 120)
    assert len(name) == 120 and name.startswith("Copy of y")
    second = library_copy_name([name], long, 120)
    assert len(second) == 120 and second.endswith(" (2)") and second != name


def test_the_update_plan_text_counts_joins_and_names_what_was_changed_here():
    class Row:
        def __init__(self, name):
            self.name = name

    rows = [Row("A"), Row("B")]
    assert update_plan_text(rows, rows[:1], [], "tile", "Line") == (
        "The site library has 2 new tiles and 1 newer version for Line."
    )
    assert update_plan_text([], [], rows[:1], "type", "every group") == (
        "A was changed here and keeps the edits."
    )
    assert update_plan_text(rows[:1], [], rows, "type", "X") == (
        "The site library has 1 new type for X. A, B were changed here and keep the edits."
    )
    assert update_plan_text([], [], [], "tile", "every label") == (
        "The tiles here match the site library for every label."
    )
