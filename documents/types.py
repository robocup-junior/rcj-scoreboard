"""The document type library: site types (superuser), a tournament's own copies, and the
documents made from them.

A type is a starting point. Nothing flows by itself: a copy copies its library template once,
a document copies its template once, and editing a template never touches either. The ways back
are "Update from library" (a copy) and "Update from template" (a document). Nothing is copied
into a tournament, and no document is added to a league, by itself.
"""

import json
import uuid
from copy import deepcopy
from decimal import Decimal
from operator import attrgetter

from django.db import transaction

from core.richtext import sanitize_host_html
from documents.library import FIELDS as TEMPLATE_FIELDS
from documents.models import Document, DocumentType, ReviewAssignment
from documents.review import sync_review_blocks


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
        "deadline_zone": type.deadline_zone,
        "late_policy": type.late_policy,
        "late_penalty_percent": type.late_penalty_percent,
        "counts_toward_ranking": type.counts_toward_ranking and not type.unscored,
        "score_mode": type.score_mode,
        "scoring": {**deepcopy(type.scoring), **({"unscored": True} if type.unscored else {})},
        "blocks": deepcopy(type.blocks),
    }


def _blank_fields(name: str) -> dict:
    return {
        "name": name,
        "requirement": Document.Requirement.OPTIONAL,
        "hand_in": Document.HandIn.FORM,
        "late_policy": Document.LatePolicy.ACCEPT_LATE,
        "score_mode": Document.ScoreMode.ABSOLUTE,
        "scoring": {"unscored": True},
        "blocks": default_blocks(Document.HandIn.FORM, name),
    }


def free_name(league, name: str, *, tournament=None, exclude_pk=None) -> str:
    """``name``, or ``name (2)``, ``name (3)`` and so on: the first that no document of ``league``
    has (any case), not counting the document ``exclude_pk``. With no league, the tournament's
    league-less documents count."""
    rows = Document.objects.filter(league=league).exclude(pk=exclude_pk)
    if league is None:
        rows = rows.filter(tournament=tournament)
    taken = {n.lower() for n in rows.values_list("name", flat=True)}
    candidate, n = name, 1
    while candidate.lower() in taken:
        n += 1
        suffix = f" ({n})"
        candidate = name[: Document._meta.get_field("name").max_length - len(suffix)] + suffix
    return candidate


@transaction.atomic
def add_document(league, type=None, name=None, *, deadline=None) -> Document:
    """A new document in ``league``: a copy of ``type``'s settings and rubric, or an empty one
    called ``name`` when there is no type. Unless ``name`` is given, a document from a type is
    named after it (``free_name`` when the league already has one of that name); the caller
    checks a given name is free (``documents.forms.name_taken``). ``deadline`` starts the
    hand-in deadline."""
    order = 1000 + Document.objects.filter(league=league).count()
    if type is None:
        fields = _blank_fields(name)
    else:
        fields = {**_fields_of(type), "name": name or free_name(league, type.name)}
    document = Document.objects.create(
        league=league,
        tournament=league.tournament,
        order=order,
        default_deadline=deadline,
        **fields,
    )
    if type is not None and type.rubric:
        sync_review_blocks(league, deepcopy(type.rubric), config=document)
    return document


def types_for_league(tournament, league):
    """The tournament types "Add document" offers a league: league-scoped, for its sport or any."""
    return DocumentType.objects.filter(
        tournament=tournament,
        scope=DocumentType.Scope.LEAGUE,
        sport__in=["", league.league_type],
    ).order_by("name")


# ---------------------------------------------------------------------------
# Reset to type
# ---------------------------------------------------------------------------

#: The fields a type governs, as ``Document`` attribute names, with what the host reads.
TYPE_FIELDS = {
    "requirement": "Requirement",
    "hand_in": "Hand-in",
    "file_formats": "File formats",
    "max_file_mb": "Largest file",
    "counts_toward_ranking": "Counts toward the ranking",
    "score_mode": "Scoring",
    "late_policy": "Late hand-ins",
    "late_penalty_percent": "Late penalty",
    "rubric": "Rubric",
    "blocks": "Hand-in form",
    "description": "Description",
}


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
        "rubric": rubric_signature(rubric),
        "description": document.description or "",
    }


def type_differences(document: Document) -> list[str]:
    """The keys of ``TYPE_FIELDS`` in which ``document`` differs from its type; empty for a
    document with no type and for one right after it was added. File formats count only when a
    file is handed in: the settings page stores its default list for any other hand-in."""
    if document.type_id is None:
        return []
    want, have = _type_values(document.type), _document_values(document)
    differing = [key for key in TYPE_FIELDS if want[key] != have[key]]
    if Document.HandIn.FILE not in (want["hand_in"], have["hand_in"]):
        differing = [key for key in differing if key != "file_formats"]
    return differing


#: The parts of a document the template governs: the settings (and the name), the team-facing
#: blocks, and the rubric. The scoring settings (score mode, counting toward the ranking, the
#: scoring dict) belong to the settings; the rubric's level values travel with the rubric.
PARTS = ("general", "blocks", "rubric")


@transaction.atomic
def update_from_template(document: Document, parts=PARTS) -> int:
    """Make ``document`` its template again, whatever was edited, for ``parts`` (all by
    default). ``general``: every template-governed setting, including the description, file
    formats and scoring, and the name (``free_name`` when the league already has a document of
    that name). ``blocks``: the team-facing blocks. ``rubric``: the whole rubric with its
    descriptions, required flags and levels; not for a document with no league. The deadline,
    the scope, the teams' hand-ins and the reviewer assignments of rubric blocks that still
    exist stay; those of blocks that go are removed. Returns how many reviewer assignments that
    removed."""
    type = document.type
    fields = _fields_of(type)
    if "general" in parts:
        for field, value in fields.items():
            if field != "blocks":
                setattr(document, field, value)
        document.name = free_name(
            document.league, type.name, tournament=document.tournament, exclude_pk=document.pk
        )
    if "blocks" in parts:
        document.blocks = fields["blocks"]
    document.save()
    if "rubric" not in parts or not document.league_id:
        return 0
    rubric = deepcopy(type.rubric)
    for block in rubric:
        for question in block.get("questions", []):
            # sync_review_blocks keeps the levels of a question that posts none.
            question.setdefault("levels", None)
    assignments = ReviewAssignment.objects.filter(review_block__document=document)
    before = assignments.count()
    sync_review_blocks(document.league, rubric, config=document)
    return before - assignments.count()


def link_shared(document):
    """Give ``document`` and the documents of the same type in the tournament's other leagues one
    ``shared_key`` (the existing one when any has it), so they read as one document created
    together. A document with no type is never linked."""
    if document.type_id is None:
        return
    others = list(
        Document.objects.filter(
            tournament_id=document.tournament_id, type_id=document.type_id, league__isnull=False
        ).exclude(pk=document.pk)
    )
    if not others:
        return
    key = next((o.shared_key for o in others if o.shared_key), None) or uuid.uuid4()
    for row in [document, *others]:
        if row.shared_key != key:
            row.shared_key = key
            row.save(update_fields=["shared_key"])
