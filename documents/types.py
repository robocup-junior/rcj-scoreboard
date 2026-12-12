"""The document type library: site types (superuser), a tournament's own copies, and the
documents made from them.

A type is a starting point. Nothing flows by itself: a copy copies its library template once,
a document copies its template once, and editing a template never touches either. The ways back
are "Update from library" (a copy) and "Update from template" (a document). Nothing is copied
into a tournament, and no document is added to a league, by itself.
"""

import json
from copy import deepcopy
from datetime import datetime, time
from decimal import Decimal
from operator import attrgetter

from django.db import transaction

from core.richtext import sanitize_host_html
from core.web.library_copy import library_copy_name
from documents.deadlines import AOE, AOE_VALUE
from documents.library import FIELDS as TEMPLATE_FIELDS
from documents.models import Document, DocumentType, ReviewAssignment
from documents.rubric import sync_review_blocks


def default_blocks(hand_in: str, label: str) -> list[dict]:
    """The team-facing question tree of an empty document handed in as ``hand_in``."""

    def question(qid, qtype, title):
        return {"question_id": qid, "type": qtype, "title": title, "required": False}

    if hand_in == Document.HandIn.FILE:
        questions = [question("file", "file", f"{label} (file)")]
    elif hand_in == Document.HandIn.LINK:
        questions = [question("link", "url", f"Link to your {label.lower()}")]
    else:
        questions = [question("text", "input", f"{label} (text)")]
    return [{"block_id": "main", "title": label, "questions": questions}]


@transaction.atomic
def copy_to_tournament(site_types, tournament) -> list[DocumentType]:
    """Editable copies of ``site_types`` for ``tournament``, linked to their source."""
    copies = []
    done = set(
        DocumentType.objects.filter(tournament=tournament, source__isnull=False).values_list(
            "source_id", flat=True
        )
    )
    for site in site_types:
        if site.pk in done:
            continue
        copy = DocumentType(tournament=tournament, source=site)
        _take_from(copy, site)
        copy.save()
        copies.append(copy)
    return copies


def _take_from(copy: DocumentType, site: DocumentType) -> None:
    for field in TEMPLATE_FIELDS:
        setattr(copy, field, deepcopy(getattr(site, field)))


@transaction.atomic
def copy_in_library(site: DocumentType) -> DocumentType:
    """A new site library template ``Copy of <name>`` with every setting, hand-in form and rubric
    of ``site``. Linked to nothing: no tournament copy is a copy of it."""
    taken = DocumentType.objects.filter(tournament__isnull=True).values_list("name", flat=True)
    copy = DocumentType()
    _take_from(copy, site)
    copy.name = library_copy_name(taken, site.name, DocumentType._meta.get_field("name").max_length)
    copy.save()
    return copy


@transaction.atomic
def update_from_library(copy: DocumentType) -> None:
    """Replace every setting of the tournament copy with its library template's current state.
    Documents made from the copy are not touched."""
    _take_from(copy, copy.source)
    copy.save()


def _fields_of(type: DocumentType) -> dict:
    """The ``Document`` columns a type fills."""
    return {
        "type": type,
        "description": type.description,
        "requirement": type.requirement,
        "hand_in": type.hand_in,
        "file_formats": list(type.formats),
        "max_file_mb": type.max_file_mb,
        "max_length": type.max_length,
        "deadline_zone": type.deadline_zone,
        "late_policy": type.late_policy,
        "late_penalty_percent": type.late_penalty_percent,
        "counts_toward_ranking": type.counts_toward_ranking and not type.unscored,
        "scoring": {**deepcopy(type.scoring), **({"unscored": True} if type.unscored else {})},
        "blocks": deepcopy(type.blocks),
    }


def blank_type_fields(name: str) -> dict:
    """The settings of a new empty template: the model's defaults, unscored, with the
    one-question form."""
    return {
        "name": name,
        "unscored": True,
        "blocks": default_blocks(Document.HandIn.FORM, name),
    }


def _blank_fields(name: str) -> dict:
    """A new empty document: the settings of a new empty template."""
    fields = blank_type_fields(name)
    unscored = fields.pop("unscored")
    return {**fields, "scoring": {"unscored": unscored}}


def free_name(league, name: str, *, exclude_pk=None) -> str:
    """``name``, or ``name (2)``, ``name (3)`` and so on: the first that no document of ``league``
    has (any case), not counting the document ``exclude_pk``."""
    rows = Document.objects.filter(league=league).exclude(pk=exclude_pk)
    taken = {n.lower() for n in rows.values_list("name", flat=True)}
    candidate, n = name, 1
    while candidate.lower() in taken:
        n += 1
        suffix = f" ({n})"
        candidate = name[: Document._meta.get_field("name").max_length - len(suffix)] + suffix
    return candidate


def new_document(league, type=None, name=None, *, deadline=None) -> Document:
    """An unsaved new document of ``league``: a copy of ``type``'s settings, or an empty one
    called ``name`` when there is no type. Unless ``name`` is given, a document from a type is
    named after it (``free_name`` when the league already has one of that name); the caller
    checks a given name is free (``documents.forms.name_taken``). ``deadline`` starts the
    hand-in deadline. The type's rubric is stored on Save (``DocumentAddView.after_form``) or
    by the tests' ``add_document``."""
    if type is None:
        fields = _blank_fields(name)
    else:
        fields = {**_fields_of(type), "name": name or free_name(league, type.name)}
    if deadline is None:
        defaults = getattr(league, "document_defaults", None)
        if defaults and defaults.deadline:
            deadline = datetime.combine(defaults.deadline, time(23, 59), tzinfo=AOE)
            fields["deadline_zone"] = AOE_VALUE
    return Document(
        league=league,
        tournament=league.tournament,
        order=1000 + Document.objects.filter(league=league).count(),
        default_deadline=deadline,
        **fields,
    )


def templates_for_league(league):
    """The tournament templates "Add document" offers a league: those for everyone and those for
    the league's sport."""
    return DocumentType.objects.filter(
        tournament=league.tournament_id, audience__in=["", league.league_type]
    ).order_by("name")


# ---------------------------------------------------------------------------
# Reset to type
# ---------------------------------------------------------------------------

#: The ``Document`` attributes a type governs.
TYPE_FIELDS = (
    "requirement",
    "hand_in",
    "file_formats",
    "max_file_mb",
    "max_length",
    "counts_toward_ranking",
    "scoring",
    "late_policy",
    "late_penalty_percent",
    "rubric",
    "blocks",
    "description",
)


def _scoring_of(scoring) -> dict:
    """``scoring`` without an ``unscored: false`` the settings page stores."""
    return {k: v for k, v in (scoring or {}).items() if k != "unscored" or v}


def rubric_signature(payload) -> list:
    """A comparable form of a rubric tree (the payload of ``sync_review_blocks``): titles,
    weights, scales, descriptions, required flags and levels."""
    return [
        (
            b["client_key"],
            b["title"],
            Decimal(str(b.get("weight", 1))),
            [
                (
                    q["client_key"],
                    q["title"],
                    sanitize_host_html(q.get("description") or ""),
                    int(q["scale_least"]),
                    int(q["scale_most"]),
                    bool(q.get("required", True)),
                    json.dumps(q.get("levels") or None, sort_keys=True),
                )
                for q in b.get("questions", [])
            ],
        )
        for b in payload
    ]


def _type_values(type: DocumentType) -> dict:
    fields = _fields_of(type)
    return {
        **{key: fields[key] for key in TYPE_FIELDS if key in fields},
        "scoring": _scoring_of(fields["scoring"]),
        "rubric": rubric_signature(type.rubric),
    }


def _document_values(document: Document) -> dict:
    # Sorted here so a prefetch of ``review_blocks__questions`` answers it in no queries.
    by_order = attrgetter("order", "id")
    rubric = [
        {
            "client_key": block.client_key,
            "title": block.title,
            "weight": block.weight,
            "questions": [
                {
                    "client_key": q.client_key,
                    "title": q.title,
                    "description": q.description,
                    "scale_least": q.scale_least,
                    "scale_most": q.scale_most,
                    "required": q.required,
                    "levels": q.levels,
                }
                for q in sorted(block.questions.all(), key=by_order)
            ],
        }
        for block in sorted(document.review_blocks.all(), key=by_order)
    ]
    return {
        **{key: getattr(document, key) for key in TYPE_FIELDS if key != "rubric"},
        "file_formats": list(document.file_formats or []),
        "scoring": _scoring_of(document.scoring),
        "rubric": rubric_signature(rubric),
        "description": document.description or "",
    }


def type_differences(document: Document, type_values: dict | None = None) -> list[str]:
    """The keys of ``TYPE_FIELDS`` in which ``document`` differs from its type; empty for a
    document with no type and for one right after it was added. File formats count only when a
    file is handed in: the settings page stores its default list for any other hand-in.
    ``type_values``: a dict a caller checking many documents passes, so each type is read once."""
    if document.type_id is None:
        return []
    if type_values is None:
        want = _type_values(document.type)
    else:
        if document.type_id not in type_values:
            type_values[document.type_id] = _type_values(document.type)
        want = type_values[document.type_id]
    have = _document_values(document)
    differing = [key for key in TYPE_FIELDS if want[key] != have[key]]
    if Document.HandIn.FILE not in (want["hand_in"], have["hand_in"]):
        differing = [key for key in differing if key != "file_formats"]
    return differing


#: The parts of a document the template governs: the settings (and the name), the team-facing
#: blocks, and the rubric. The scoring settings (counting toward the ranking, the
#: scoring dict) belong to the settings; the rubric's level values travel with the rubric.
PARTS = ("general", "blocks", "rubric")


@transaction.atomic
def update_from_template(document: Document, parts=PARTS) -> int:
    """Make ``document`` its template again, whatever was edited, for ``parts`` (all by
    default). ``general``: every template-governed setting, including the description, file
    formats and scoring, and the name (``free_name`` when the league already has a document of
    that name). ``blocks``: the team-facing blocks. ``rubric``: the whole rubric with its
    descriptions, required flags and levels. The deadline, the teams' hand-ins and the reviewer assignments of rubric blocks that still
    exist stay; those of blocks that go are removed. Returns how many reviewer assignments that
    removed."""
    type = document.type
    fields = _fields_of(type)
    if "general" in parts:
        for field, value in fields.items():
            # The deadline and the zone it is read in stay together: both are the document's.
            if field not in ("blocks", "deadline_zone"):
                setattr(document, field, value)
        document.name = free_name(document.league, type.name, exclude_pk=document.pk)
    if "blocks" in parts:
        document.blocks = fields["blocks"]
    document.save()
    if "general" in parts:
        # The description was replaced: the Cabinet files it links are the ones it now names.
        from documents.items import sync_linked_files

        sync_linked_files(document)
    if "rubric" not in parts:
        return 0
    rubric = deepcopy(type.rubric)
    for block in rubric:
        for question in block.get("questions", []):
            # sync_review_blocks keeps the levels of a question that posts none.
            question.setdefault("levels", None)
    assignments = ReviewAssignment.objects.filter(review_block__document=document)
    before = assignments.count()
    sync_review_blocks(document, rubric)
    return before - assignments.count()
