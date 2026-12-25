"""The rubric of a document: validate a posted block tree, sync it onto the review rows, and seed
the rubric panel of the editors (``review_builder.js``)."""

import json
from decimal import Decimal
from itertools import pairwise

from django.db import transaction

from core.richtext import sanitize_host_html
from core.rule_graph.units import INT_MAX
from documents.blocks import builder_can_load
from documents.coverage import sync_coverage
from documents.models.blocks import SCALE_SPAN_MAX, id_errors, title_errors, tree_errors
from documents.scoring import level_ranges, rubric_blocks


def points_line(maximum) -> str:
    """The rubric tab's read-only line."""
    return f"Max {Decimal(str(maximum)).normalize():f} points"


def _is_whole_number(value) -> bool:
    """An int, or a finite float with no fractional part (``json.loads`` also yields NaN)."""
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


#: ``ReviewBlock.client_key`` and ``ReviewQuestion.client_key`` are 64-character columns.
CLIENT_KEY_MAX_LENGTH = 64
#: ``ReviewBlock.title``, ``ReviewQuestion.title`` and ``ReviewBlock.weight`` (max_digits 6,
#: decimal_places 2) bounds: a longer title or a larger weight would fail the save.
BLOCK_TITLE_MAX_LENGTH = 200
QUESTION_TITLE_MAX_LENGTH = 300
BLOCK_WEIGHT_LIMIT = 10**4


def validate_review_blocks_payload(blocks) -> list[str]:
    """The shape errors (empty: valid) of a posted rubric tree (the ``review_builder.js`` POST
    contract), before ``sync_review_blocks`` touches the database. A ``client_key`` is unique among
    the blocks, or among the questions of one block."""
    seen_blocks, seen_questions = set(), set()

    def block_errors(prefix, block):
        seen_questions.clear()
        errors = id_errors(prefix, block, "client_key", seen_blocks, limit=CLIENT_KEY_MAX_LENGTH)
        errors += title_errors(prefix, block, BLOCK_TITLE_MAX_LENGTH)
        weight = block.get("weight")
        if weight is not None and (
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not 0 <= weight < BLOCK_WEIGHT_LIMIT  # also rejects NaN
        ):
            errors.append(
                f"{prefix}: 'weight' must be a non-negative number below {BLOCK_WEIGHT_LIMIT} "
                "if set."
            )
        return errors

    def question_errors(prefix, question):
        errors = id_errors(
            prefix, question, "client_key", seen_questions, limit=CLIENT_KEY_MAX_LENGTH
        )
        errors += title_errors(prefix, question, QUESTION_TITLE_MAX_LENGTH)
        problems = (_scale_problem(question), _levels_problem(question.get("levels")))
        return errors + [f"{prefix}: {problem}" for problem in problems if problem]

    return tree_errors(blocks, block_errors, question_errors)


def _scale_problem(question) -> str:
    least, most = question.get("scale_least"), question.get("scale_most")
    if (
        isinstance(least, bool)
        or isinstance(most, bool)
        or not isinstance(least, int)
        or not isinstance(most, int)
        or least >= most
    ):
        return "'scale_least'/'scale_most' must be integers with least < most."
    if most - least > SCALE_SPAN_MAX:
        return f"'scale_least'/'scale_most' may span at most {SCALE_SPAN_MAX} points."
    if least < -INT_MAX or most > INT_MAX:  # what their columns hold
        return f"'scale_least'/'scale_most' must be between -{INT_MAX} and {INT_MAX}."
    return ""


def _levels_problem(levels) -> str:
    """What is wrong with a question's rubric levels (empty: nothing, or no levels)."""
    if levels is None:
        return ""
    if not isinstance(levels, list) or not all(
        isinstance(level, dict)
        and isinstance(level.get("label", ""), str)
        and isinstance(level.get("description", ""), str)
        and not isinstance(level.get("points"), bool)
        and isinstance(level.get("points"), (int, float))
        for level in levels
    ):
        return "'levels' must be a list of {points, to, description} objects."
    if not all(_is_whole_number(level["points"]) for level in levels):
        # A reviewer's score is a whole number, so a level worth 0.5 could never be picked.
        return "the points of a level must be whole numbers."
    if len({level["points"] for level in levels}) != len(levels):
        return "two levels give the same points."
    if any(
        level.get("to") is not None
        and (
            isinstance(level["to"], bool)
            or not _is_whole_number(level["to"])
            or level["to"] < level["points"]
        )
        for level in levels
    ):
        return "a level's range must end on a whole number at or above its start."
    ranges = level_ranges(levels)
    if any(last >= following[0] for (_first, last, _level), following in pairwise(ranges)):
        return "two level ranges overlap."
    if ranges and ranges[-1][1] - ranges[0][0] > SCALE_SPAN_MAX:
        return f"the levels may span at most {SCALE_SPAN_MAX} points."
    return ""


@transaction.atomic
def sync_review_blocks(config, payload) -> None:
    """``sync_rubric`` for a document. The reviewer assignments of a removed section go with it,
    so who covers which team is worked out again."""
    sync_rubric(config, payload)
    sync_coverage(config)


@transaction.atomic
def sync_rubric(owner, payload) -> None:
    """Make ``payload``, a rubric tree checked with ``validate_review_blocks_payload``, the rubric
    of ``owner`` (an interview; a document through ``sync_review_blocks``), by ``client_key``: new
    entries are created, known ones updated, and those missing from the tree deleted. The scores a
    judge gave a removed question stay stored but no longer count."""
    existing_blocks = {b.client_key: b for b in owner.review_blocks.all()}
    seen_block_keys = set()

    for order, block in enumerate(payload):
        key = block["client_key"]
        seen_block_keys.add(key)
        title = block["title"]
        weight = Decimal(str(block["weight"] if block.get("weight") is not None else 1))
        row = existing_blocks.get(key)
        if row is None:
            row = owner.review_blocks.create(
                client_key=key, title=title, weight=weight, order=order
            )
        else:
            row.title, row.weight, row.order = title, weight, order
            row.save(update_fields=["title", "weight", "order"])

        existing_questions = {q.client_key: q for q in row.questions.all()}
        seen_question_keys = set()
        for qorder, question in enumerate(block.get("questions", [])):
            qkey = question["client_key"]
            seen_question_keys.add(qkey)
            fields = {
                "title": question["title"],
                "description": sanitize_host_html(question.get("description") or ""),
                "scale_least": int(question["scale_least"]),
                "scale_most": int(question["scale_most"]),
                "required": bool(question.get("required", True)),
                "order": qorder,
            }
            # A builder that posts no levels leaves a rubric's levels alone.
            if "levels" in question:
                fields["levels"] = question["levels"] or None
            qrow = existing_questions.get(qkey)
            if qrow is None:
                row.questions.create(client_key=qkey, **fields)
            else:
                for field_name, value in fields.items():
                    setattr(qrow, field_name, value)
                qrow.save(update_fields=list(fields))
        row.questions.exclude(client_key__in=seen_question_keys).delete()

    owner.review_blocks.exclude(client_key__in=seen_block_keys).delete()


class PostedRubric:
    """The rubric panel of a combined editor save: ``rubric_json`` (and ``rubric_editor``), which
    ``review_builder.js`` writes on submit. Nothing posted (the script did not run) means
    ``present`` is false and the rubric is left alone: emptying it would also delete its reviewer
    assignments."""

    def __init__(self, post):
        self.raw = post.get("rubric_json") or ""
        self.present = bool(self.raw.strip())
        self.from_raw_editor = post.get("rubric_editor") == "json"
        self.payload = None
        self.errors = []
        if self.present:
            try:
                self.payload = json.loads(self.raw)
                self.errors = validate_review_blocks_payload(self.payload)
            except json.JSONDecodeError as exc:
                self.errors = [f"Invalid JSON: {exc}"]

    def context(self, saved, points):
        """What the builder panel needs. Re-render what the host submitted, not the saved rows:
        the builder seeds from the posted blocks when it can load them; otherwise, or when the
        save came from the raw editor (whose extra keys the builder would drop), the text reopens
        in the raw editor and the builder keeps the saved blocks so saving never writes ``[]``."""
        seed, raw = saved, None
        if self.present:
            if not self.from_raw_editor and builder_can_load(self.payload):
                seed = self.payload
            else:
                raw = self.raw
        return {
            "seed": seed,
            "raw_rubric_json": raw,
            "rubric_errors": [f"Rubric: {e}" for e in self.errors],
            "points": points,
        }


def rubric_seed(item) -> list[dict]:
    """The saved rubric of a document or an interview as the JSON tree ``sync_review_blocks`` and
    the builder take."""
    return [
        {
            "client_key": block.client_key,
            "title": block.title,
            "weight": float(block.weight),
            "questions": [
                {
                    "client_key": question.client_key,
                    "title": question.title,
                    "description": question.description,
                    "scale_least": question.scale_least,
                    "scale_most": question.scale_most,
                    "required": question.required,
                    "levels": question.levels,
                }
                for question in block.questions.all()
            ],
        }
        for block in rubric_blocks(item)
    ]
