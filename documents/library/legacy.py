"""Template files and rows from before upload settings moved into the question.

Once a template had ``hand_in``, ``formats`` and ``max_file_mb`` of its own, and a question could
be a picture, video, PDF or zip upload, a ``file`` upload that took its formats and size from
those settings, or a ``select``. :func:`upgrade_blocks` turns such blocks into today's: one
``file`` type with its own formats, size and number of files, and one ``choice`` type. A
template file in the old form is upgraded when it is imported (``documents.library._check``);
the one-off script that migrated the demo databases used it too.
"""

from copy import deepcopy

#: What each old upload type allowed: ``(extensions, megabytes)``.
_FIXED_UPLOADS = {
    "picture": (["png", "jpg", "jpeg", "gif", "webp", "bmp"], 5),
    "movie": (["mp4"], 500),
    "pdf": (["pdf"], 20),
    "zip": (["zip"], 50),
}

#: The settings a template had besides its blocks; an old file has them, a new one never.
SETTING_FIELDS = ("hand_in", "formats", "max_file_mb")


def _upgrade_question(question, formats, max_file_mb):
    kind = question.get("type")
    if kind in _FIXED_UPLOADS:
        question["type"] = "file"
        question["formats"], question["max_file_mb"] = _FIXED_UPLOADS[kind]
        question["formats"] = list(question["formats"])
    elif kind == "file" and "formats" not in question:
        # The old file question read the settings; without formats it accepted only PDFs.
        question["formats"] = [
            f.lower().lstrip(".") for f in formats or [] if isinstance(f, str)
        ] or ["pdf"]
        question["max_file_mb"] = max_file_mb or 20
    elif kind == "select":
        question["type"] = "choice"
        question["max_choices"] = 1


def upgrade_blocks(blocks, formats=None, max_file_mb=None) -> list:
    """A copy of ``blocks`` in today's question types. ``formats`` and ``max_file_mb`` are the
    old settings the document or template had."""
    blocks = deepcopy(blocks)
    for block in blocks if isinstance(blocks, list) else []:
        for question in block.get("questions", []) if isinstance(block, dict) else []:
            if isinstance(question, dict):
                _upgrade_question(question, formats, max_file_mb)
    return blocks
