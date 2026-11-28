"""Helpers for a document's question tree (``Document.blocks``) that the editors, the team form
and the results page share."""

import json
import re

from core.richtext import sanitize_answer_html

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


def is_empty_answer(value) -> bool:
    """Whether a stored answer says nothing: missing, ``None``, blank or whitespace-only text,
    ``[]`` or ``{}``. A scale answer of 0 is an answer."""
    if isinstance(value, str):
        value = value.strip()
    return value in (None, "", [], {})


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


def builder_seed(saved, form):
    """``(builder_blocks, raw_blocks_json)`` for the block builder of a settings page.

    Seed the builder from the submitted blocks on an invalid POST so a failed save does not
    discard the host's unsaved edits. JSON the builder cannot load falls back to the saved
    blocks: the builder would start empty, and saving that empty builder writes `[]`. The
    submitted text then reopens in the raw JSON editor so the host can fix it instead of
    retyping it. A save made from the raw editor (``blocks_editor=json``, set by the builder's
    submit handler) also reopens there even when the builder could load it: the builder keeps
    only the keys it models, so loading would silently drop any extra keys the host typed on
    the next save."""
    builder_blocks = saved
    raw_blocks_json = None
    if not form.is_bound and not builder_can_load(saved):
        # Saved blocks the builder cannot read open in the raw editor, not as a blank builder
        # whose next save would write ``[]``.
        raw_blocks_json = json.dumps(saved, indent=2)
    if form.is_bound:
        raw = form.data.get("blocks_json") or ""
        try:
            # Parse like ``clean_blocks_json``: blank means no blocks.
            submitted = json.loads(raw.strip() or "[]")
        except json.JSONDecodeError:
            submitted = None
        from_raw_editor = form.data.get("blocks_editor") == "json"
        if not from_raw_editor and builder_can_load(submitted):
            builder_blocks = submitted
        else:
            raw_blocks_json = raw
    return builder_blocks, raw_blocks_json


def choice_options(question, team=None):
    """The options of a ``choice`` question as ``team`` sees them: an option imported from the
    team list (it has a ``team_id``) is left out for that team itself when the question says a
    team cannot choose its own team. Options typed by hand are never left out."""
    options = question.get("options") or []
    if team is not None and question.get("exclude_own_team"):
        return [o for o in options if o.get("team_id") != team.pk]
    return list(options)


def shown_answer(question, answer):
    """``answer`` as a page shows it under ``question``. Pages print a rich-text (``input``)
    answer as HTML, so it is cleaned here, whatever it was saved as: an organizer can change a
    question's type after a team saved a plain answer (a link, say) under the same id."""
    if question.get("type") == "input" and answer not in (None, ""):
        return sanitize_answer_html(str(answer))
    return answer


def render_blocks(config, submission, version=None):
    """``config``'s blocks with a hand-in's answers and files on each question, for the pages
    that show it (a template cannot index a dict by a variable key). Without ``version`` it is
    the live draft (the team's own page); with one it is that kept ``SubmissionVersion``, what
    reviewers see. A draft question also carries its ``revision``, the token a save sends back
    as ``base_revision``."""
    live = (
        {f.question_id: f for f in submission.files.all()}
        if version is None and submission.pk
        else {}
    )
    answers = version.answers if version is not None else submission.answers
    blocks = []
    for block in config.blocks or []:
        questions = []
        for question in block.get("questions", []):
            qid = question["question_id"]
            if version is None:
                file = live.get(qid)
            else:
                kept = version.file_for(qid)
                file = {"original_name": kept["original_name"]} if kept else None
            entry = {
                **question,
                "answer": shown_answer(question, answers.get(qid, "")),
                "file": file,
                "revision": submission.answer_revisions.get(qid, ""),
            }
            if question.get("type") == "choice":
                entry["options"] = choice_options(question, submission.team)
                entry["picked"] = choice_keys(entry["answer"])
                entry["picked_labels"] = choice_labels(question, entry["answer"])
                entry["pick_many"] = (question.get("max_choices") or 1) > 1
                entry["pick_single"] = not entry["pick_many"]
                entry["pick_choices"] = [(o["key"], o["label"]) for o in entry["options"]]
                first = (entry["picked"] or [""])[0]
                entry["pick_selected"] = entry["picked"] if entry["pick_many"] else first
            questions.append(entry)
        blocks.append({**block, "questions": questions})
    return blocks
