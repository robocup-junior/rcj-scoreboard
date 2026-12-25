"""The team side of a document: the live draft and Submit.

The question tree is the document's ``blocks`` JSON (``documents.models.validate_blocks_shape``);
the reviewers' side is in ``documents.review``.

``Submission.answers`` (and the ``SubmissionFile`` rows) are the draft the team edits, one
question at a time (:func:`save_answer`, :func:`upload_answer_file`). Nothing but
:func:`submit` writes a ``SubmissionVersion`` or ``Submission.submitted_at``; reviews, scores and
Status read those, never the draft. The functions here assume the caller holds the row lock of
the submission (``documents.portal_api`` takes it) and has checked that it may be edited.
"""

from dataclasses import dataclass
from datetime import datetime
from html import unescape

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils import timezone
from django.utils.html import strip_tags

from core.richtext import sanitize_answer_html
from documents.blocks import choice_options
from documents.forms import DocumentFileUploadForm
from documents.models import Document, Submission, SubmissionFile, newest_version_prefetch
from documents.review_changes import reopen_reviews


def hand_ins(teams) -> dict:
    """``{team: [Submission]}``: one per document that is on for each of ``teams``, in the
    documents' order. A document the team never opened has an unsaved, empty one: reading creates
    nothing. Four queries however many teams."""
    documents: dict = {}
    for document in Document.objects.on().filter(league_id__in={t.league_id for t in teams}):
        documents.setdefault(document.league_id, []).append(document)
    drafts = {
        (s.team_id, s.document_id): s
        for s in Submission.objects.filter(
            team__in=teams, document__in=[d for ds in documents.values() for d in ds]
        ).prefetch_related("files", newest_version_prefetch())
    }
    result = {}
    for team in teams:
        rows = result[team] = []
        for document in documents.get(team.league_id, []):
            submission = drafts.get((team.pk, document.pk)) or Submission()
            submission.team, submission.document = team, document
            rows.append(submission)
    return result


class AnswerRejected(Exception):
    """A save, upload or Submit refused; ``str(exc)`` is the message the team reads."""


def _questions(config):
    """``(block, question)`` of every question the team answers (not the explanation texts)."""
    return [
        (block, question)
        for block in config.blocks or []
        for question in block.get("questions", [])
        if question["type"] != "explanationOnly"
    ]


def _find_question(config, question_id):
    return next((q for _block, q in _questions(config) if q["question_id"] == question_id), None)


def _clean_answer(team, question, value):
    """The stored form of ``value`` as the answer to ``question``, or ``None`` when it is blank
    (a blank answer is removed). Checks the shape of this one answer only: type, options,
    length. Raises ``AnswerRejected``."""
    qtype = question["type"]
    if qtype == "choice":
        if value is None or value == "":
            return None
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(k, str) for k in value):
            raise AnswerRejected("Select a valid option.")
        picked = list(dict.fromkeys(k for k in value if k))
        if not picked:
            return None
        valid = {o["key"] for o in choice_options(question, team)}
        limit = question.get("max_choices") or 1
        if any(k not in valid for k in picked):
            raise AnswerRejected("Select a valid option.")
        if len(picked) > limit:
            raise AnswerRejected(
                "Pick one." if limit == 1 else f"Pick at most {limit} (you picked {len(picked)})."
            )
        return picked

    raw = "" if value is None else str(value).strip()
    if qtype == "input":
        raw = sanitize_answer_html(raw)
        # A blank rich-text editor still emits an empty wrapper tag (e.g. "<p><br></p>"): blank
        # is judged on the visible text and images, not on other markup.
        visible_length = text_length(raw)
        blank = not visible_length and "<img" not in raw
    else:
        visible_length = len(raw)
        blank = not raw
    if blank:
        return None

    max_len = question.get("max_length")
    if max_len and visible_length > max_len:
        raise AnswerRejected(f"Maximum length is {max_len} characters.")
    if qtype == "url":
        try:
            URLValidator(schemes=["http", "https"])(raw)
        except ValidationError:
            raise AnswerRejected("Enter a full link starting with http:// or https://.") from None
    elif qtype == "scale":
        scale = question.get("scale") or {}
        least, most = scale.get("least"), scale.get("most")
        try:
            numeric = int(raw)
        except ValueError:
            raise AnswerRejected("Answer must be a whole number.") from None
        if least is not None and most is not None and not (least <= numeric <= most):
            raise AnswerRejected(f"Answer must be between {least} and {most}.")
        return numeric
    return raw


def text_length(html):
    """Characters a team wrote in a text answer: the visible text, not the markup."""
    return len(unescape(strip_tags(html)).strip())


def written_length(config, answers):
    """Characters of all the written (text) answers in ``answers``: what the document's
    ``max_length`` limits."""
    return sum(
        text_length(answers[q["question_id"]])
        for _block, q in _questions(config)
        if q["type"] == "input" and q["question_id"] in answers
    )


def _check_total(config, before, after):
    """Refuse ``after`` (the answers with one changed) when it is over the document's limit and
    longer than ``before``: a team over a limit set later can still shorten its answers."""
    limit = config.max_length
    if not limit:
        return
    total = written_length(config, after)
    if total > limit and total > written_length(config, before):
        raise AnswerRejected(
            f"The whole document may have at most {limit} characters; "
            f"with this answer it would have {total}."
        )


@dataclass
class SaveResult:
    saved_at: datetime
    #: The question's new revision: send it back as ``base_revision`` with the next save.
    revision: str
    #: Another editor changed this question since ``base_revision``; this save still won.
    conflict: bool
    #: With a conflict: the answer this save replaced (the other editor's), else ``None``.
    current: object = None


def save_answer(submission, question_id, value, *, base_revision=None):
    """Store ``value`` as the draft answer to ``question_id`` and touch nothing else, so two
    editors changing different questions never lose each other's answers. A blank value removes
    the answer. If the question was saved by someone else after ``base_revision`` (the revision
    this editor last saw) the later save wins and the result says so."""
    config = submission.document
    question = _find_question(config, question_id)
    if question is None:
        raise AnswerRejected("Unknown question.")
    if question["type"] == "file":
        raise AnswerRejected("Upload a file for this question.")
    stored = _clean_answer(submission.team, question, value)

    now = timezone.now()
    previous = submission.answers.get(question_id)
    stored_revision = submission.answer_revisions.get(question_id, "")
    if previous == stored:
        # Nothing changes: keep the revision, so another tab holding it sees no conflict.
        return SaveResult(now, stored_revision, False)
    revision = now.isoformat()
    conflict = (base_revision or "") != stored_revision
    answers = dict(submission.answers)
    if stored is None:
        answers.pop(question_id, None)
    else:
        answers[question_id] = stored
    if question["type"] == "input":
        _check_total(config, submission.answers, answers)
    submission.answers = answers
    submission.answer_revisions = {**submission.answer_revisions, question_id: revision}
    submission.save(update_fields=["answers", "answer_revisions"])
    return SaveResult(now, revision, conflict, previous if conflict else None)


def _file_question(config, question_id):
    question = _find_question(config, question_id)
    if question is None or question["type"] != "file":
        raise AnswerRejected("Unknown question.")
    return question


def _touch_revision(submission, question_id):
    revision = timezone.now().isoformat()
    submission.answer_revisions = {**submission.answer_revisions, question_id: revision}
    submission.save(update_fields=["answer_revisions"])
    return revision


def upload_answer_file(submission, question_id, upload):
    """Keep ``upload`` as a draft file of the file question ``question_id`` after checking its
    format and size. A question that takes one file has it replaced; one that takes several
    refuses a file beyond its ``max_files``. Returns ``(SubmissionFile, revision)``."""
    question = _file_question(submission.document, question_id)
    form = DocumentFileUploadForm(files={"file": upload}, question=question)
    if not form.is_valid():
        raise AnswerRejected(" ".join(form.errors.get("file", ["Invalid file."])))
    upload.seek(0)
    kept = SubmissionFile.objects.filter(submission=submission, question_id=question_id)
    max_files = question.get("max_files") or 1
    if max_files == 1:
        kept.delete()
    elif kept.count() >= max_files:
        raise AnswerRejected(f"This question takes at most {max_files} files; remove one first.")
    stored = SubmissionFile.objects.create(
        submission=submission, question_id=question_id, file=upload, original_name=upload.name
    )
    return stored, _touch_revision(submission, question_id)


def remove_answer_file(submission, question_id, file_id):
    """Drop the draft file ``file_id`` of ``question_id``; the revision of the question. A file a
    submitted version refers to stays in storage for that version."""
    _file_question(submission.document, question_id)
    SubmissionFile.objects.filter(
        submission=submission, question_id=question_id, pk=file_id
    ).delete()
    return _touch_revision(submission, question_id)


def _answered_ids(submission):
    """The ids of the questions the draft answers (a stored answer or an uploaded file)."""
    ids = set(submission.answers)
    if submission.pk:
        ids |= {f.question_id for f in submission.files.all()}
    return ids


def _needs_answer(question, team):
    """Whether Submit needs an answer to ``question``: required, and, for a choice, with
    options to choose from."""
    if not question.get("required"):
        return False
    return question["type"] != "choice" or bool(choice_options(question, team))


def required_missing(submission):
    """``[{"question_id", "title", "block_title"}]``: the required questions the draft has no
    answer to, in form order."""
    answered = _answered_ids(submission)
    return [
        {
            "question_id": question["question_id"],
            "title": question["title"],
            "block_title": block.get("title", ""),
        }
        for block, question in _questions(submission.document)
        if _needs_answer(question, submission.team) and question["question_id"] not in answered
    ]


@dataclass
class SubmitResult:
    #: Required questions without an answer; when set nothing was submitted.
    missing: list
    submitted_at: datetime | None = None
    late: bool = False
    version: object = None


def submit(submission, user, *, share=None):
    """Hand in the draft: check the required questions, then keep it as a new version and stamp
    ``submitted_at`` (the one place that does). ``user`` is the staff member submitting as the
    team, ``None`` for a contact. A submit after the deadline is marked late with the
    document's penalty; a later one on time (the team got an extension) clears both, but keeps a
    penalty that is not the document's: a host typed it. ``share`` (when not ``None``) sets
    ``Submission.public``. Submitting a draft that equals the last version again (a double click)
    adds no version. A newer version (not the first) hands the reviews on it back to their
    reviewers (``reopen_reviews``)."""
    missing = required_missing(submission)
    if missing:
        return SubmitResult(missing)
    config = submission.document
    now = timezone.now()
    current = submission.submitted_version()
    fields = []
    if share is not None and submission.public != share:
        submission.public = share
        fields.append("public")
    if current is not None and not submission.has_unsubmitted_changes(current):
        if fields:
            submission.save(update_fields=fields)
        return SubmitResult([], submission.submitted_at, current.late, current)
    if not _answered_ids(submission):
        raise AnswerRejected("Nothing to submit yet: answer at least one question.")
    total = written_length(config, submission.answers)
    if config.max_length and total > config.max_length:
        raise AnswerRejected(
            f"Shorten your written answers: the whole document may have at most "
            f"{config.max_length} characters, it has {total}."
        )
    late = submission.is_late(config, at=now)
    if late:
        submission.penalty_percent = max(submission.penalty_percent, config.late_penalty_percent)
    elif submission.late and submission.penalty_percent == config.late_penalty_percent:
        submission.penalty_percent = 0
    submission.late = late
    fields += ["late", "penalty_percent"]
    submission.submitted_at = now
    submission.save(update_fields=[*fields, "submitted_at"])
    version = submission.record_version(saved_by=user, late=late, at=now)
    if current is not None:
        reopen_reviews(submission, version, now=now)
    return SubmitResult([], now, late, version)


def status_of(submission):
    """``{"key", "answered", "required", "total"}``: ``key`` is ``missing`` (nothing answered,
    never submitted), ``draft`` (answers, never submitted), ``submitted``, ``changed`` (the
    draft differs from the last submitted version) or ``late`` (last submitted after the
    deadline); ``answered`` of ``total`` questions are answered, ``required`` of them must be."""
    questions = [q for _block, q in _questions(submission.document)]
    answered = _answered_ids(submission)
    if submission.submitted_at is None:
        key = "draft" if answered else "missing"
    elif submission.has_unsubmitted_changes():
        key = "changed"
    else:
        key = "late" if submission.late else "submitted"
    return {
        "key": key,
        "answered": sum(q["question_id"] in answered for q in questions),
        "required": sum(_needs_answer(q, submission.team) for q in questions),
        "total": len(questions),
    }
