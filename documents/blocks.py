"""Helpers for a document's question tree (``Document.blocks``) that the editors, the team form
and the results page share."""

import re

#: How the description editor writes an attached Cabinet file: a relative placeholder path that
#: survives sanitizing; the team page swaps it for the file's download link.
CABINET_LINK_RE = re.compile(r"/cabinet-file/(\d+)/")


def choice_keys(answer):
    """The option keys a stored ``choice`` answer holds (always a list; blank gives ``[]``)."""
    if isinstance(answer, list):
        return [k for k in answer if k]
    return [answer] if answer else []


def choice_labels(question, answer):
    """The labels of the options a stored ``choice`` answer picked, in the answer's order."""
    labels = {o.get("key"): o.get("label") for o in question.get("options") or []}
    return [labels.get(k, k) for k in choice_keys(answer)]


def choice_questions(config) -> list[dict]:
    """The ``choice`` questions of ``config``'s form, in order. Blocks the builder cannot read
    (a ``null`` entry an older save left) are skipped."""
    return [
        q
        for block in config.blocks or []
        if isinstance(block, dict) and isinstance(block.get("questions"), list)
        for q in block["questions"]
        if isinstance(q, dict) and q.get("type") == "choice"
    ]


def builder_can_load(blocks):
    """Whether ``document_builder.js`` can seed from ``blocks``.

    ``review_builder.js`` reads blocks the same way, so the rubric panel uses this guard too.

    The builder reads ``block_id`` on every block and ``question_id`` on every entry of a
    ``questions`` list. A ``null`` there throws and the builder starts empty; other non-objects
    load as blank entries. A ``questions`` value that is not a list loads as ``[]``, so the next
    save would silently drop that block's saved questions. This guard rejects every non-object
    block or question and every non-list ``questions``, which covers all three. Other shape
    errors still load and stay visible for the host to fix."""
    return isinstance(blocks, list) and all(
        isinstance(block, dict)
        and isinstance(block.get("questions"), list)
        and all(isinstance(question, dict) for question in block["questions"])
        for block in blocks
    )
