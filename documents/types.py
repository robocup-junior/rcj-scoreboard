"""The document type library: site types (superuser), a tournament's own copies, and the
documents made from them.

A type is a starting point. A document copies the type's settings once; editing a type never
touches a document, and "Reset to type" is the only way back. Nothing is copied into a
tournament, and no document is added to a league, by itself.
"""

import json
import uuid
from copy import deepcopy
from decimal import Decimal
from operator import attrgetter

from django.db import transaction

from documents.models import Document, DocumentType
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


def free_name(league, name):
    """``name``, or ``name (2)``, ``name (3)`` ... when the league already has a document of
    that name."""
    taken = set(Document.objects.filter(league=league).values_list("name", flat=True))
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        candidate = f"{name} ({n})"
    return candidate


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
        copy = DocumentType.objects.get(pk=site.pk)
        copy.pk = None
        copy.tournament, copy.source = tournament, site
        copy.blocks, copy.rubric = deepcopy(site.blocks), deepcopy(site.rubric)
        copy.formats, copy.scoring = list(site.formats), deepcopy(site.scoring)
        copy.save()
        copies.append(copy)
    return copies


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


@transaction.atomic
def add_document(league, type=None, name=None, *, deadline=None) -> Document:
    """A new document in ``league``: a copy of ``type``'s settings and rubric (named after the
    type unless ``name`` is given), or an empty one called ``name`` when there is no type. The
    name gets a number when the league already has one of it. ``deadline`` starts the
    hand-in deadline."""
    order = 1000 + Document.objects.filter(league=league).count()
    if type is None:
        fields = _blank_fields(name)
    else:
        fields = {**_fields_of(type), "name": free_name(league, name or type.name)}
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


@transaction.atomic
def add_wide_document(tournament, type=None, name=None, sport="") -> Document:
    """A document for everyone (``sport`` blank) or for one sport, from ``type`` or empty. It
    has no league, so no rubric, and is never scored."""
    fields = (
        _blank_fields(name) if type is None else {**_fields_of(type), "name": name or type.name}
    )
    fields["scoring"] = {**fields["scoring"], "unscored": True}
    fields["counts_toward_ranking"] = False
    return Document.objects.create(
        league=None,
        sport=sport,
        tournament=tournament,
        order=1000 + Document.objects.filter(tournament=tournament, league__isnull=True).count(),
        **fields,
    )


def types_for_league(tournament, league):
    """The tournament types "Add document" offers a league: league-scoped, for its sport or any."""
    return DocumentType.objects.filter(
        tournament=tournament,
        scope=DocumentType.Scope.LEAGUE,
        sport__in=["", league.league_type],
    ).order_by("name")


def types_for_everyone(tournament):
    return DocumentType.objects.filter(
        tournament=tournament, scope=DocumentType.Scope.EVERYONE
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
    """A comparable form of a rubric tree (the payload of ``sync_review_blocks``)."""
    return [
        (
            b["client_key"],
            b["title"],
            Decimal(str(b.get("weight", 1))),
            [
                (
                    q["client_key"],
                    q["title"],
                    int(q["scale_least"]),
                    int(q["scale_most"]),
                    json.dumps(q.get("levels") or None, sort_keys=True),
                    bool(q.get("bonus")),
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
                    "scale_least": q.scale_least,
                    "scale_most": q.scale_most,
                    "levels": q.levels,
                    "bonus": q.bonus,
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
    document with no type and for one right after it was added."""
    if document.type_id is None:
        return []
    want, have = _type_values(document.type), _document_values(document)
    return [key for key in TYPE_FIELDS if want[key] != have[key]]


@transaction.atomic
def reset_to_type(document: Document) -> list[str]:
    """Put every type-governed field of ``document`` back to its type; the name, the deadline,
    the scope and the teams' hand-ins stay. Returns the labels of the fields that changed."""
    changed = type_differences(document)
    if not changed:
        return []
    type, fields = document.type, _fields_of(document.type)
    for key in changed:
        if key != "rubric":
            setattr(document, key, fields[key])
    if "rubric" in changed and document.league_id:
        sync_review_blocks(document.league, deepcopy(type.rubric), config=document)
    scoring = dict(document.scoring or {})
    scoring.update(type.scoring)
    scoring.pop("unscored", None)
    document.scoring = {**scoring, **({"unscored": True} if type.unscored else {})}
    document.save()
    return [TYPE_FIELDS[key] for key in changed]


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
