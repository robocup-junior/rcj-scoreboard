"""The documents made from a tournament's templates.

A template is a starting point: a document copies it once, and editing the template never touches the
document. "Update from template" is the way back. No document is added to a league by itself. (The
templates themselves, and their copies in a tournament: ``documents.library``.)
"""

import json
from copy import deepcopy
from decimal import Decimal

from django.db import transaction

from core.names import free_name_in
from core.richtext import sanitize_host_html
from documents.models import Document, DocumentType, ReviewAssignment
from documents.rubric import rubric_seed, sync_review_blocks


def team_options(league) -> list[dict]:
    """The options of a choice question that takes the league's teams: one per team, by name."""
    return [
        {"key": f"t{team.pk}", "label": team.name, "team_id": team.pk, "league": league.abbrev}
        for team in league.teams.order_by("name")
    ]


def fill_team_options(blocks, league) -> list[dict]:
    """``blocks`` (a template's, copied) with the options of every choice question that has
    ``teams_as_options`` filled in with the teams of ``league``."""
    blocks = deepcopy(blocks)
    for block in blocks:
        for question in block.get("questions", []):
            if question.get("type") == "choice" and question.get("teams_as_options"):
                question["options"] = team_options(league)
    return blocks


def _fields_of(type: DocumentType, league=None) -> dict:
    """The ``Document`` columns a type fills; with ``league``, the choice questions that take
    teams as options get that league's teams."""
    return {
        "type": type,
        "description": type.description,
        "requirement": type.requirement,
        "max_length": type.max_length,
        "deadline_zone": type.deadline_zone,
        "late_policy": type.late_policy,
        "late_penalty_percent": type.late_penalty_percent,
        "counts_toward_ranking": type.counts_toward_ranking and not type.unscored,
        "scoring": {**deepcopy(type.scoring), **({"unscored": True} if type.unscored else {})},
        "blocks": fill_team_options(type.blocks, league) if league else deepcopy(type.blocks),
    }


def blank_type_fields(name: str) -> dict:
    """The settings of a new empty template: the model's defaults, unscored, no blocks."""
    return {"name": name, "unscored": True, "blocks": []}


def _blank_fields(name: str) -> dict:
    """A new empty document: the settings of a new empty template."""
    fields = blank_type_fields(name)
    unscored = fields.pop("unscored")
    return {**fields, "scoring": {"unscored": unscored}}


def new_document(league, type=None, name=None) -> Document:
    """An unsaved new document of ``league``: a copy of ``type``'s settings, or an empty one
    called ``name`` when there is no type. Unless ``name`` is given, a document from a type is
    named after it (numbered when the league already has one of that name); the caller
    checks a given name is free (``documents.forms.name_taken``). The type's rubric is stored on Save (``DocumentAddView.after_form``) or
    by the tests' ``add_document``."""
    if type is None:
        fields = _blank_fields(name)
    else:
        name = name or free_name_in(Document.objects.filter(league=league), type.name)
        fields = {**_fields_of(type, league), "name": name}
    if league.document_deadline:
        fields["deadline_zone"] = league.document_deadline_zone
    return Document(
        league=league,
        tournament=league.tournament,
        order=1000 + Document.objects.filter(league=league).count(),
        default_deadline=league.document_deadline,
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


def _comparable_blocks(blocks):
    """``blocks`` as the template comparison reads them: the options of the choice questions that
    take teams as options left out (a document has its league's teams there, a template none),
    and a block without a ``weight`` has the default 1."""
    return [
        {
            "weight": 1,
            **block,
            "questions": [
                {k: v for k, v in q.items() if k not in ("options", "import")}
                if isinstance(q, dict) and q.get("teams_as_options")
                else q
                for q in block.get("questions", [])
            ],
        }
        if isinstance(block, dict)
        else block
        for block in blocks or []
    ]


def _type_values(type: DocumentType) -> dict:
    fields = _fields_of(type)
    return {
        **{key: fields[key] for key in TYPE_FIELDS if key in fields},
        "blocks": _comparable_blocks(fields["blocks"]),
        "scoring": _scoring_of(fields["scoring"]),
        "rubric": rubric_signature(type.rubric),
    }


def _document_values(document: Document) -> dict:
    return {
        **{key: getattr(document, key) for key in TYPE_FIELDS if key != "rubric"},
        "blocks": _comparable_blocks(document.blocks),
        "scoring": _scoring_of(document.scoring),
        "rubric": rubric_signature(rubric_seed(document)),
        "description": document.description or "",
    }


def type_differences(document: Document, type_values: dict | None = None) -> list[str]:
    """The keys of ``TYPE_FIELDS`` in which ``document`` differs from its type; empty for a
    document with no type and for one right after it was added. The blocks include the settings
    of their questions (a file upload's formats and size); the options of a choice question that
    takes teams as options do not count. ``type_values``: a dict a caller checking many documents
    passes, so each type is read once."""
    if document.type_id is None:
        return []
    if type_values is None:
        want = _type_values(document.type)
    else:
        if document.type_id not in type_values:
            type_values[document.type_id] = _type_values(document.type)
        want = type_values[document.type_id]
    have = _document_values(document)
    return [key for key in TYPE_FIELDS if want[key] != have[key]]


#: The parts of a document the template governs: the settings (and the name), the team-facing
#: blocks, and the rubric. The scoring settings (counting toward the ranking, the
#: scoring dict) belong to the settings; the rubric's level values travel with the rubric.
PARTS = ("general", "blocks", "rubric")


@transaction.atomic
def update_from_template(document: Document, parts=PARTS) -> int:
    """Make ``document`` its template again, whatever was edited, for ``parts`` (all by
    default). ``general``: every template-governed setting, including the description and
    scoring, and the name (numbered when the league already has another document of
    that name). ``blocks``: the team-facing blocks. ``rubric``: the whole rubric with its
    descriptions, required flags and levels. The deadline, the teams' hand-ins and the reviewer assignments of rubric blocks that still
    exist stay; those of blocks that go are removed. Returns how many reviewer assignments that
    removed."""
    type = document.type
    fields = _fields_of(type, document.league)
    if "general" in parts:
        for field, value in fields.items():
            # The deadline and the zone it is read in stay together: both are the document's.
            if field not in ("blocks", "deadline_zone"):
                setattr(document, field, value)
        others = Document.objects.filter(league=document.league).exclude(pk=document.pk)
        document.name = free_name_in(others, type.name)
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
