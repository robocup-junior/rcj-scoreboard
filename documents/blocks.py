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


def choice_options(question, team=None):
    """The options of a ``choice`` question as ``team`` sees them: an option imported from the
    team list (it has a ``team_id``) is left out for that team itself when the question says a
    team cannot choose its own team. Options typed by hand are never left out."""
    options = question.get("options") or []
    if team is not None and question.get("exclude_own_team"):
        return [o for o in options if o.get("team_id") != team.pk]
    return list(options)


def render_blocks(config, submission, version=None, *, errors=None, answers=None):
    """``config``'s blocks with a hand-in's answers and files on each question, for the pages
    that show or edit it (a template cannot index a dict by a variable key). ``version`` shows
    one kept ``SubmissionVersion`` instead of the live answers; its files point at the live row
    of the same question, which is what the review download URL takes. ``answers`` stands in for
    the live answers and ``errors`` (question id to messages) marks questions: a rejected POST
    is shown again with what the team typed."""
    live = {f.question_id: f for f in submission.files.all()} if submission.pk else {}
    if answers is None:
        answers = version.answers if version is not None else submission.answers
    errors = errors or {}
    blocks = []
    for block in config.blocks or []:
        questions = []
        for question in block.get("questions", []):
            qid = question["question_id"]
            if version is None:
                file = live.get(qid)
            else:
                kept = version.file_for(qid)
                file = (
                    {"pk": live[qid].pk, "original_name": kept["original_name"]}
                    if kept and qid in live
                    else None
                )
            entry = {
                **question,
                "answer": answers.get(qid, ""),
                "file": file,
                "errors": errors.get(qid) or [],
            }
            if question.get("type") == "choice":
                entry["options"] = choice_options(question, submission.team)
                entry["picked"] = choice_keys(entry["answer"])
                entry["picked_labels"] = choice_labels(question, entry["answer"])
                entry["pick_many"] = (question.get("max_choices") or 1) > 1
            questions.append(entry)
        blocks.append({**block, "questions": questions})
    return blocks
