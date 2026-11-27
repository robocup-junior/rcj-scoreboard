"""A document's question tree (``blocks``): its question types, id limits and shape check."""

#: The question types of the team-facing form; a ``run`` question is review-only and rejected by
#: ``validate_blocks_shape`` like any other unknown type.

DOCUMENT_QUESTION_TYPES = frozenset(
    {
        "explanationOnly",
        "input",
        "select",
        "choice",
        "scale",
        "picture",
        "movie",
        "pdf",
        "zip",
        "file",
        "url",
    }
)
#: ``file`` takes the formats and size the document allows (soccer documents);
#: the others keep their fixed per-type rules.
DOCUMENT_FILE_QUESTION_TYPES = frozenset({"picture", "movie", "pdf", "zip", "file"})

#: Below this many reviewers who scored a given question, compute_document_scores
#: falls back to a plain average; at or above it, the single highest and single
#: lowest raw score are dropped before averaging (an "Olympic trim").
MINIMUM_REVIEWER = 5

#: ``question_id`` is stored in ``CharField(max_length=64)`` columns
#: (``SubmissionFile``/``SubmissionImage``) -- longer ids would pass on SQLite
#: and fail with a DataError on PostgreSQL, so the shape validators reject
#: them up front.
QUESTION_ID_MAX_LENGTH = 64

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
        if not isinstance(option, dict) or not option.get("key") or not option.get("label"):
            errors.append(f"{qprefix}, option {k + 1}: requires non-empty 'key' and 'label'.")
            continue
        if option["key"] in seen:
            errors.append(f"{qprefix}, option {k + 1}: duplicate key '{option['key']}'.")
        seen.add(option["key"])
        team_id = option.get("team_id")
        if team_id is not None and (isinstance(team_id, bool) or not isinstance(team_id, int)):
            errors.append(f"{qprefix}, option {k + 1}: 'team_id' must be a whole number.")
    if "import" in question and not isinstance(question["import"], dict):
        errors.append(f"{qprefix}: 'import' must be an object.")
    max_choices = question.get("max_choices", 1)
    if isinstance(max_choices, bool) or not isinstance(max_choices, int) or max_choices < 1:
        errors.append(f"{qprefix}: 'max_choices' must be a whole number of at least 1.")
    return errors


def validate_blocks_shape(blocks):
    """Validate the shape of a ``Document.blocks`` JSON tree.

    Returns a list of human-readable error strings (empty = valid). Does
    not mutate ``blocks``. Every block needs a unique string ``block_id`` +
    ``title`` + a ``questions`` array; every question needs a unique string
    ``question_id`` + a ``type`` in ``DOCUMENT_QUESTION_TYPES`` + ``title``,
    plus type-specific shape (``scale`` needs ``scale.least < scale.most``,
    ``select`` needs a non-empty ``options`` array of ``{key, label}``).

    Block/question ids are minted by whoever authors the JSON; any non-empty string of at most
    ``QUESTION_ID_MAX_LENGTH`` characters works.
    """
    errors = []
    if not isinstance(blocks, list):
        return ["blocks must be a JSON array."]

    seen_block_ids = set()
    seen_question_ids = set()
    for i, block in enumerate(blocks):
        prefix = f"Block {i + 1}"
        if not isinstance(block, dict):
            errors.append(f"{prefix}: must be a JSON object.")
            continue

        block_id = block.get("block_id")
        if not block_id or not isinstance(block_id, str):
            errors.append(f"{prefix}: missing or invalid 'block_id' (must be a non-empty string).")
        elif block_id in seen_block_ids:
            errors.append(f"{prefix}: duplicate block_id '{block_id}'.")
        else:
            seen_block_ids.add(block_id)

        if not block.get("title") or not isinstance(block.get("title"), str):
            errors.append(f"{prefix}: missing or invalid 'title'.")

        questions = block.get("questions")
        if not isinstance(questions, list):
            errors.append(f"{prefix}: 'questions' must be a JSON array.")
            questions = []

        for j, question in enumerate(questions):
            qprefix = f"{prefix}, question {j + 1}"
            if not isinstance(question, dict):
                errors.append(f"{qprefix}: must be a JSON object.")
                continue

            question_id = question.get("question_id")
            if not question_id or not isinstance(question_id, str):
                errors.append(
                    f"{qprefix}: missing or invalid 'question_id' (must be a non-empty string)."
                )
            elif len(question_id) > QUESTION_ID_MAX_LENGTH:
                errors.append(
                    f"{qprefix}: 'question_id' must be at most {QUESTION_ID_MAX_LENGTH} characters."
                )
            elif question_id in seen_question_ids:
                errors.append(f"{qprefix}: duplicate question_id '{question_id}'.")
            else:
                seen_question_ids.add(question_id)

            qtype = question.get("type")
            if qtype not in DOCUMENT_QUESTION_TYPES:
                errors.append(
                    f"{qprefix}: invalid 'type' {qtype!r} "
                    f"(must be one of {sorted(DOCUMENT_QUESTION_TYPES)})."
                )

            if not question.get("title") or not isinstance(question.get("title"), str):
                errors.append(f"{qprefix}: missing or invalid 'title'.")

            if qtype == "scale":
                scale = question.get("scale")
                if (
                    not isinstance(scale, dict)
                    or not isinstance(scale.get("least"), int)
                    or not isinstance(scale.get("most"), int)
                    or scale.get("least") >= scale.get("most")
                ):
                    errors.append(
                        f"{qprefix}: 'scale' questions require "
                        "{'least': int, 'most': int} with least < most."
                    )

            if qtype == "select":
                options = question.get("options")
                if not isinstance(options, list) or not options:
                    errors.append(
                        f"{qprefix}: 'select' questions require a non-empty 'options' array."
                    )
                else:
                    for k, option in enumerate(options):
                        if (
                            not isinstance(option, dict)
                            or not option.get("key")
                            or not option.get("label")
                        ):
                            errors.append(
                                f"{qprefix}, option {k + 1}: requires non-empty 'key' and 'label'."
                            )

            if qtype == "choice":
                errors += _choice_shape_errors(qprefix, question)

            max_length = question.get("max_length")
            if max_length is not None and (not isinstance(max_length, int) or max_length <= 0):
                errors.append(f"{qprefix}: 'max_length' must be a positive integer if set.")

    return errors
