"""The rubric of a document: validate a posted block tree, sync it onto the review rows, and seed
the rubric panel of the editors (``review_builder.js``)."""

import json
from decimal import Decimal

from django.db import transaction
from django.utils.translation import gettext as _

from core.richtext import sanitize_host_html
from documents.blocks import builder_can_load
from documents.coverage import sync_coverage
from documents.models import ReviewBlock, ReviewQuestion
from documents.scoring import level_ranges


def points_line(maximum) -> str:
    """The rubric tab's read-only line."""
    return _("Max %(points)s points") % {"points": f"{Decimal(str(maximum)).normalize():f}"}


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


def _invalid(where, key) -> str:
    return _("%(where)s: missing or invalid '%(key)s'.") % {"where": where, "key": key}


def _too_long(where, key, limit) -> str:
    return _("%(where)s: '%(key)s' must be at most %(limit)s characters.") % {
        "where": where,
        "key": key,
        "limit": limit,
    }


def _duplicate_key(where, value) -> str:
    return _("%(where)s: duplicate %(key)s '%(value)s'.") % {
        "where": where,
        "key": "client_key",
        "value": value,
    }


def validate_review_blocks_payload(blocks):
    """Validate the shape of a posted review-block JSON tree (the
    ``review_builder.js`` POST contract) before
    ``sync_review_blocks`` touches the database. Returns a list of
    human-readable error strings (empty = valid)."""
    errors = []
    if not isinstance(blocks, list):
        return [_("blocks must be a JSON array.")]

    seen_block_keys = set()
    for i, block in enumerate(blocks):
        prefix = _("Block %(block)s") % {"block": i + 1}
        if not isinstance(block, dict):
            errors.append(_("%(where)s: must be a JSON object.") % {"where": prefix})
            continue

        client_key = block.get("client_key")
        if not client_key or not isinstance(client_key, str):
            errors.append(_invalid(prefix, "client_key"))
        elif len(client_key) > CLIENT_KEY_MAX_LENGTH:
            errors.append(_too_long(prefix, "client_key", CLIENT_KEY_MAX_LENGTH))
        elif client_key in seen_block_keys:
            errors.append(_duplicate_key(prefix, client_key))
        else:
            seen_block_keys.add(client_key)

        if not block.get("title") or not isinstance(block.get("title"), str):
            errors.append(_invalid(prefix, "title"))
        elif len(block["title"]) > BLOCK_TITLE_MAX_LENGTH:
            errors.append(_too_long(prefix, "title", BLOCK_TITLE_MAX_LENGTH))

        weight = block.get("weight")
        if weight is not None and (
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not 0 <= weight < BLOCK_WEIGHT_LIMIT  # also rejects NaN
        ):
            errors.append(
                _("%(where)s: 'weight' must be a non-negative number below %(limit)s if set.")
                % {"where": prefix, "limit": BLOCK_WEIGHT_LIMIT}
            )

        questions = block.get("questions")
        if not isinstance(questions, list):
            errors.append(_("%(where)s: 'questions' must be a JSON array.") % {"where": prefix})
            questions = []

        seen_question_keys = set()
        for j, question in enumerate(questions):
            qprefix = _("%(block)s, question %(question)s") % {"block": prefix, "question": j + 1}
            where = {"where": qprefix}
            if not isinstance(question, dict):
                errors.append(_("%(where)s: must be a JSON object.") % where)
                continue

            qkey = question.get("client_key")
            if not qkey or not isinstance(qkey, str):
                errors.append(_invalid(qprefix, "client_key"))
            elif len(qkey) > CLIENT_KEY_MAX_LENGTH:
                errors.append(_too_long(qprefix, "client_key", CLIENT_KEY_MAX_LENGTH))
            elif qkey in seen_question_keys:
                errors.append(_duplicate_key(qprefix, qkey))
            else:
                seen_question_keys.add(qkey)

            if not question.get("title") or not isinstance(question.get("title"), str):
                errors.append(_invalid(qprefix, "title"))
            elif len(question["title"]) > QUESTION_TITLE_MAX_LENGTH:
                errors.append(_too_long(qprefix, "title", QUESTION_TITLE_MAX_LENGTH))

            least, most = question.get("scale_least"), question.get("scale_most")
            if (
                isinstance(least, bool)
                or isinstance(most, bool)
                or not isinstance(least, int)
                or not isinstance(most, int)
                or least >= most
            ):
                errors.append(
                    _("%(where)s: 'scale_least'/'scale_most' must be integers with least < most.")
                    % where
                )

            levels = question.get("levels")
            if levels is not None:
                if not isinstance(levels, list) or not all(
                    isinstance(level, dict)
                    and isinstance(level.get("label", ""), str)
                    and isinstance(level.get("description", ""), str)
                    and not isinstance(level.get("points"), bool)
                    and isinstance(level.get("points"), (int, float))
                    for level in levels
                ):
                    errors.append(
                        _("%(where)s: 'levels' must be a list of %(shape)s objects.")
                        % {**where, "shape": "{points, to, description}"}
                    )
                elif not all(_is_whole_number(level["points"]) for level in levels):
                    # A reviewer's score is a whole number, so a level worth 0.5 could never
                    # be picked.
                    errors.append(
                        _("%(where)s: the points of a level must be whole numbers.") % where
                    )
                elif len({level["points"] for level in levels}) != len(levels):
                    errors.append(_("%(where)s: two levels give the same points.") % where)
                elif any(
                    level.get("to") is not None
                    and (
                        isinstance(level["to"], bool)
                        or not isinstance(level["to"], (int, float))
                        or not _is_whole_number(level["to"])
                        or level["to"] < level["points"]
                    )
                    for level in levels
                ):
                    errors.append(
                        _(
                            "%(where)s: a level's range must end on a whole number at or above "
                            "its start."
                        )
                        % where
                    )
                elif any(
                    last >= following[0]
                    for (_first, last, _level), following in zip(
                        level_ranges(levels), level_ranges(levels)[1:], strict=False
                    )
                ):
                    errors.append(_("%(where)s: two level ranges overlap.") % where)

    return errors


@transaction.atomic
def sync_review_blocks(config, payload):
    """Diff-sync a posted, already-validated block/question tree onto the
    :class:`ReviewBlock`/:class:`ReviewQuestion` rows of ``config`` (a document of one league)
    with :func:`sync_rubric`. Cascades (``ReviewAssignment`` rows for a removed block) via the
    FK's ``on_delete=CASCADE``, then re-derives who covers which team.

    Caller MUST validate with :func:`validate_review_blocks_payload`
    first -- this function assumes well-shaped input."""
    sync_rubric(
        config,
        payload,
        block_model=ReviewBlock,
        question_model=ReviewQuestion,
        owner_field="document",
    )
    # The deleted sections took their assignments with them: who covers which team changed.
    sync_coverage(config)


@transaction.atomic
def sync_rubric(owner, payload, *, block_model, question_model, owner_field):
    """Diff-sync a validated rubric tree onto ``owner.review_blocks``, keyed by client-minted
    ``client_key``: create missing, update existing, delete anything no longer present.
    ``block_model`` points at ``owner`` through ``owner_field``; ``question_model`` at its block
    through ``review_block``."""
    existing_blocks = {b.client_key: b for b in owner.review_blocks.all()}
    seen_block_keys = set()

    for order, block in enumerate(payload):
        key = block["client_key"]
        seen_block_keys.add(key)
        title = block["title"]
        weight = Decimal(str(block["weight"] if block.get("weight") is not None else 1))
        row = existing_blocks.get(key)
        if row is None:
            row = block_model.objects.create(
                **{owner_field: owner},
                client_key=key,
                title=title,
                weight=weight,
                order=order,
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
                question_model.objects.create(review_block=row, client_key=qkey, **fields)
            else:
                for field_name, value in fields.items():
                    setattr(qrow, field_name, value)
                qrow.save(update_fields=list(fields))
        row.questions.exclude(client_key__in=seen_question_keys).delete()

    owner.review_blocks.exclude(client_key__in=seen_block_keys).delete()


class PostedRubric:
    """The rubric panel of a combined editor save: ``rubric_json`` (and ``rubric_editor``), which
    ``review_builder.js`` writes on submit. Nothing posted (the script did not run) means ``present`` is false and the rubric is left alone -- never "remove every
    block", which would also delete their reviewer assignments."""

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
                self.errors = [_("Invalid JSON: %(error)s") % {"error": exc}]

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
            "rubric_errors": [_("Rubric: %(error)s") % {"error": e} for e in self.errors],
            "points": points,
        }


def rubric_seed(blocks):
    """The builder's seed (the JSON shape of ``sync_review_blocks``) of review ``blocks``."""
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
        for block in blocks.prefetch_related("questions")
    ]
