"""A document's question tree (``blocks``): its question types, id limits and shape check."""

import re

from django.utils.translation import gettext as _

#: The question types of the team-facing form; a ``run`` question is review-only and rejected by
#: ``validate_blocks_shape`` like any other unknown type.

DOCUMENT_QUESTION_TYPES = frozenset({"explanationOnly", "input", "choice", "scale", "file", "url"})

#: A ``file`` question without ``max_file_mb`` accepts files up to this many megabytes.
DEFAULT_MAX_FILE_MB = 20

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


def _must_be_whole(where, key, minimum) -> str:
    return _("%(where)s: '%(key)s' must be a whole number of at least %(minimum)s.") % {
        "where": where,
        "key": key,
        "minimum": minimum,
    }


def _choice_shape_errors(qprefix, question):
    """The shape errors of a ``choice`` question: a pick-one or pick-several question over a list
    of options ``{key, label}`` (an imported team option also has ``team_id``). The list may be
    empty while the host has not imported or typed the options yet."""
    errors = []
    options = question.get("options", [])
    if not isinstance(options, list):
        return [_("%(where)s: 'options' must be an array.") % {"where": qprefix}]
    seen = set()
    for k, option in enumerate(options):
        where = _("%(question)s, option %(option)s") % {"question": qprefix, "option": k + 1}
        if not isinstance(option, dict) or not option.get("key") or not option.get("label"):
            errors.append(_("%(where)s: requires non-empty 'key' and 'label'.") % {"where": where})
            continue
        if option["key"] in seen:
            errors.append(
                _("%(where)s: duplicate key '%(key)s'.") % {"where": where, "key": option["key"]}
            )
        seen.add(option["key"])
        team_id = option.get("team_id")
        if team_id is not None and (isinstance(team_id, bool) or not isinstance(team_id, int)):
            errors.append(_("%(where)s: 'team_id' must be a whole number.") % {"where": where})
    if "import" in question and not isinstance(question["import"], dict):
        errors.append(_("%(where)s: 'import' must be an object.") % {"where": qprefix})
    if not isinstance(question.get("teams_as_options", False), bool):
        errors.append(
            _("%(where)s: 'teams_as_options' must be true or false.") % {"where": qprefix}
        )
    max_choices = question.get("max_choices", 1)
    if isinstance(max_choices, bool) or not isinstance(max_choices, int) or max_choices < 1:
        errors.append(_must_be_whole(qprefix, "max_choices", 1))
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
            _(
                "%(where)s: 'file' questions require 'formats', a list of the allowed "
                "extensions in lower case without a dot (for example ['pdf', 'png'])."
            )
            % {"where": qprefix}
        )
    for key, minimum in (("max_file_mb", 1), ("max_files", 1)):
        value = question.get(key)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < minimum
        ):
            errors.append(_must_be_whole(qprefix, key, minimum))
    return errors


def validate_blocks_shape(blocks):
    """Validate the shape of a ``Document.blocks`` JSON tree.

    Returns a list of human-readable error strings (empty = valid). Does
    not mutate ``blocks``. Every block needs a unique string ``block_id`` +
    ``title`` + a ``questions`` array; every question needs a unique string
    ``question_id`` + a ``type`` in ``DOCUMENT_QUESTION_TYPES`` + ``title``,
    plus type-specific shape (``scale`` needs ``scale.least < scale.most``,
    ``file`` needs ``formats``, ``choice`` an ``options`` array of ``{key, label}``).

    Block/question ids are minted by whoever authors the JSON; any non-empty string of at most
    ``QUESTION_ID_MAX_LENGTH`` characters works.
    """
    errors = []
    if not isinstance(blocks, list):
        return [_("blocks must be a JSON array.")]

    seen_block_ids = set()
    seen_question_ids = set()
    for i, block in enumerate(blocks):
        prefix = _("Block %(block)s") % {"block": i + 1}
        if not isinstance(block, dict):
            errors.append(_("%(where)s: must be a JSON object.") % {"where": prefix})
            continue

        block_id = block.get("block_id")
        if not block_id or not isinstance(block_id, str):
            errors.append(
                _("%(where)s: missing or invalid '%(key)s' (must be a non-empty string).")
                % {"where": prefix, "key": "block_id"}
            )
        elif block_id in seen_block_ids:
            errors.append(
                _("%(where)s: duplicate %(key)s '%(value)s'.")
                % {"where": prefix, "key": "block_id", "value": block_id}
            )
        else:
            seen_block_ids.add(block_id)

        if not block.get("title") or not isinstance(block.get("title"), str):
            errors.append(
                _("%(where)s: missing or invalid '%(key)s'.") % {"where": prefix, "key": "title"}
            )

        questions = block.get("questions")
        if not isinstance(questions, list):
            errors.append(_("%(where)s: 'questions' must be a JSON array.") % {"where": prefix})
            questions = []

        for j, question in enumerate(questions):
            qprefix = _("%(block)s, question %(question)s") % {"block": prefix, "question": j + 1}
            if not isinstance(question, dict):
                errors.append(_("%(where)s: must be a JSON object.") % {"where": qprefix})
                continue

            question_id = question.get("question_id")
            if not question_id or not isinstance(question_id, str):
                errors.append(
                    _("%(where)s: missing or invalid '%(key)s' (must be a non-empty string).")
                    % {"where": qprefix, "key": "question_id"}
                )
            elif len(question_id) > QUESTION_ID_MAX_LENGTH:
                errors.append(
                    _("%(where)s: '%(key)s' must be at most %(limit)s characters.")
                    % {"where": qprefix, "key": "question_id", "limit": QUESTION_ID_MAX_LENGTH}
                )
            elif question_id in seen_question_ids:
                errors.append(
                    _("%(where)s: duplicate %(key)s '%(value)s'.")
                    % {"where": qprefix, "key": "question_id", "value": question_id}
                )
            else:
                seen_question_ids.add(question_id)

            qtype = question.get("type")
            if qtype not in DOCUMENT_QUESTION_TYPES:
                errors.append(
                    _("%(where)s: invalid 'type' %(type)s (must be one of %(types)s).")
                    % {
                        "where": qprefix,
                        "type": repr(qtype),
                        "types": sorted(DOCUMENT_QUESTION_TYPES),
                    }
                )

            if not question.get("title") or not isinstance(question.get("title"), str):
                errors.append(
                    _("%(where)s: missing or invalid '%(key)s'.")
                    % {"where": qprefix, "key": "title"}
                )

            if qtype == "scale":
                scale = question.get("scale")
                if (
                    not isinstance(scale, dict)
                    or not isinstance(scale.get("least"), int)
                    or not isinstance(scale.get("most"), int)
                    or scale.get("least") >= scale.get("most")
                ):
                    errors.append(
                        _("%(where)s: 'scale' questions require %(shape)s with least < most.")
                        % {"where": qprefix, "shape": "{'least': int, 'most': int}"}
                    )

            if qtype == "file":
                errors += _file_shape_errors(qprefix, question)

            if qtype == "choice":
                errors += _choice_shape_errors(qprefix, question)

            hint = question.get("hint")
            if hint is not None and not isinstance(hint, str):
                errors.append(_("%(where)s: 'hint' must be text.") % {"where": qprefix})

            max_length = question.get("max_length")
            if max_length is not None and (not isinstance(max_length, int) or max_length <= 0):
                errors.append(
                    _("%(where)s: 'max_length' must be a positive integer if set.")
                    % {"where": qprefix}
                )

    return errors
