"""A document's question tree (``blocks``): its question types, id limits and shape check."""

import re

#: The question types of the team-facing form; a ``run`` question is review-only and rejected by
#: ``validate_blocks_shape`` like any other unknown type.
DOCUMENT_QUESTION_TYPES = frozenset({"explanationOnly", "input", "choice", "scale", "file", "url"})

#: A ``file`` question without ``max_file_mb`` accepts files up to this many megabytes.
DEFAULT_MAX_FILE_MB = 20

#: ``question_id`` is stored in ``CharField(max_length=64)`` columns
#: (``SubmissionFile``/``SubmissionImage``) -- a longer id is a
#: DataError when it is stored, so the shape validators reject it up front.
QUESTION_ID_MAX_LENGTH = 64

#: The longest scale or range of rubric levels, last minus first (0 to 100 fits): the forms show
#: a button per point.
SCALE_SPAN_MAX = 100

#: How much of ``question_id`` goes into an upload's storage directory.
#: FileField's default ``max_length`` is 100, and a 64-char id plus the
#: tournament/team prefix would leave no room for the filename (Django's
#: storage raises SuspiciousFileOperation once the directory alone is too
#: long). The storage name is never parsed back -- rows carry the full
#: ``question_id`` -- so a prefix is enough to keep uploads grouped, and
#: the storage backend truncates/uniquifies the filename to fit.
UPLOAD_PATH_QUESTION_ID_CHARS = 32


def _choice_shape_errors(qprefix, question):
    """The shape errors of a ``choice`` question: a pick-one or pick-several question over a list
    of options ``{key, label}`` (an imported team option also has ``team_id``). The list may be
    empty while the host has not imported or typed the options yet."""
    errors = []
    options = question.get("options", [])
    if not isinstance(options, list):
        return [f"{qprefix}: 'options' must be an array."]
    seen = set()
    for k, option in enumerate(options):
        if not isinstance(option, dict) or not all(
            isinstance(option.get(name), str) and option[name] for name in ("key", "label")
        ):
            errors.append(f"{qprefix}, option {k + 1}: requires non-empty text 'key' and 'label'.")
            continue
        if option["key"] in seen:
            errors.append(f"{qprefix}, option {k + 1}: duplicate key '{option['key']}'.")
        seen.add(option["key"])
        team_id = option.get("team_id")
        if team_id is not None and (isinstance(team_id, bool) or not isinstance(team_id, int)):
            errors.append(f"{qprefix}, option {k + 1}: 'team_id' must be a whole number.")
    if "import" in question and not isinstance(question["import"], dict):
        errors.append(f"{qprefix}: 'import' must be an object.")
    if not isinstance(question.get("teams_as_options", False), bool):
        errors.append(f"{qprefix}: 'teams_as_options' must be true or false.")
    max_choices = question.get("max_choices", 1)
    if isinstance(max_choices, bool) or not isinstance(max_choices, int) or max_choices < 1:
        errors.append(f"{qprefix}: 'max_choices' must be a whole number of at least 1.")
    return errors


def _file_shape_errors(qprefix, question):
    """The shape errors of a ``file`` question: the extensions it accepts (at least one, typed
    by the organizer), an optional size limit in MB and the most files a team may add."""
    errors = []
    formats = question.get("formats")
    if (
        not isinstance(formats, list)
        or not formats
        or not all(isinstance(f, str) and re.fullmatch(r"[a-z0-9]+", f) for f in formats)
    ):
        errors.append(
            f"{qprefix}: 'file' questions require 'formats', a list of the allowed "
            "extensions in lower case without a dot (for example ['pdf', 'png'])."
        )
    for key, minimum in (("max_file_mb", 1), ("max_files", 1)):
        value = question.get(key)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < minimum
        ):
            errors.append(f"{qprefix}: '{key}' must be a whole number of at least {minimum}.")
    return errors


def tree_errors(blocks, block_errors, question_errors) -> list[str]:
    """The shape errors of a tree of blocks with questions, in reading order: that every level is
    the right kind of JSON, and what ``block_errors(prefix, block)`` and
    ``question_errors(prefix, question)`` say of each entry (``prefix`` names it)."""
    if not isinstance(blocks, list):
        return ["blocks must be a JSON array."]
    errors = []
    for i, block in enumerate(blocks):
        prefix = f"Block {i + 1}"
        if not isinstance(block, dict):
            errors.append(f"{prefix}: must be a JSON object.")
            continue
        errors += block_errors(prefix, block)
        questions = block.get("questions")
        if not isinstance(questions, list):
            errors.append(f"{prefix}: 'questions' must be a JSON array.")
            continue
        for j, question in enumerate(questions):
            qprefix = f"{prefix}, question {j + 1}"
            if isinstance(question, dict):
                errors += question_errors(qprefix, question)
            else:
                errors.append(f"{qprefix}: must be a JSON object.")
    return errors


def id_errors(prefix, entry, key, seen, *, limit=None, pattern=None, hint="") -> list[str]:
    """What is wrong with ``entry``'s id ``key``: missing, over ``limit`` characters, a character
    outside ``pattern``, or in ``seen`` already. A good id is added to ``seen``."""
    value = entry.get(key)
    if not value or not isinstance(value, str):
        return [f"{prefix}: missing or invalid '{key}'{hint}."]
    if limit and len(value) > limit:
        return [f"{prefix}: '{key}' must be at most {limit} characters."]
    if pattern and not re.fullmatch(pattern, value):
        return [f"{prefix}: '{key}' may have only letters, digits, '_' and '-'."]
    if value in seen:
        return [f"{prefix}: duplicate {key} '{value}'."]
    seen.add(value)
    return []


def title_errors(prefix, entry, limit=None) -> list[str]:
    title = entry.get("title")
    if not title or not isinstance(title, str):
        return [f"{prefix}: missing or invalid 'title'."]
    if limit and len(title) > limit:
        return [f"{prefix}: 'title' must be at most {limit} characters."]
    return []


def _scale_shape_errors(qprefix, question):
    """The shape errors of a ``scale`` question: ``{least, most}``, at most ``SCALE_SPAN_MAX``
    apart."""
    scale = question.get("scale")
    if (
        not isinstance(scale, dict)
        or not isinstance(scale.get("least"), int)
        or not isinstance(scale.get("most"), int)
        or scale.get("least") >= scale.get("most")
    ):
        return [
            f"{qprefix}: 'scale' questions require {{'least': int, 'most': int}} with least < most."
        ]
    if scale["most"] - scale["least"] > SCALE_SPAN_MAX:
        return [f"{qprefix}: a scale may span at most {SCALE_SPAN_MAX} points."]
    return []


_TYPE_SHAPE_ERRORS = {
    "scale": _scale_shape_errors,
    "file": _file_shape_errors,
    "choice": _choice_shape_errors,
}


def validate_blocks_shape(blocks) -> list[str]:
    """The shape errors (empty: valid) of a ``Document.blocks`` tree, unchanged. Every block needs
    a ``block_id``, a ``title`` and ``questions``; every question a ``question_id``, a ``type`` of
    ``DOCUMENT_QUESTION_TYPES``, a ``title`` and what its type asks for (``_TYPE_SHAPE_ERRORS``).

    Ids are minted by whoever authors the JSON and are unique in the tree. A question id has at
    most ``QUESTION_ID_MAX_LENGTH`` letters, digits, ``_`` and ``-``: it is part of links, element
    ids and upload folders.
    """
    seen_blocks, seen_questions = set(), set()
    hint = " (must be a non-empty string)"

    def block_errors(prefix, block):
        return id_errors(prefix, block, "block_id", seen_blocks, hint=hint) + title_errors(
            prefix, block
        )

    def question_errors(prefix, question):
        errors = id_errors(
            prefix,
            question,
            "question_id",
            seen_questions,
            limit=QUESTION_ID_MAX_LENGTH,
            pattern=r"[A-Za-z0-9_-]+",
            hint=hint,
        )
        qtype = question.get("type")
        if not isinstance(qtype, str) or qtype not in DOCUMENT_QUESTION_TYPES:
            errors.append(
                f"{prefix}: invalid 'type' {qtype!r} "
                f"(must be one of {sorted(DOCUMENT_QUESTION_TYPES)})."
            )
        errors += title_errors(prefix, question)
        if isinstance(qtype, str) and qtype in _TYPE_SHAPE_ERRORS:
            errors += _TYPE_SHAPE_ERRORS[qtype](prefix, question)
        hint_text = question.get("hint")
        if hint_text is not None and not isinstance(hint_text, str):
            errors.append(f"{prefix}: 'hint' must be text.")
        max_length = question.get("max_length")
        if max_length is not None and (not isinstance(max_length, int) or max_length <= 0):
            errors.append(f"{prefix}: 'max_length' must be a positive integer if set.")
        return errors

    return tree_errors(blocks, block_errors, question_errors)
