"""The team side of a document: the live draft and Submit.

The question tree is the document's ``blocks`` JSON (``documents.models.validate_blocks_shape``);
the rubric and the reviewers' queue live in ``documents.review``.

``Submission.answers`` (and the ``SubmissionFile`` rows) are the draft the team edits, one
question at a time (:func:`save_answer`, :func:`upload_answer_file`). Nothing but
:func:`submit` writes a ``SubmissionVersion`` or ``Submission.submitted_at``; reviews, scores and
Status read those, never the draft. The functions here assume the caller holds the row lock of
the submission (``documents.portal_api`` takes it) and has checked that it may be edited.
"""

import re
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.views.generic import View

from core.archive import locks_tournament
from core.richtext import sanitize_answer_html
from core.roles import Cap
from documents.blocks import CABINET_LINK_RE, choice_options, render_blocks
from documents.forms import DocumentFileUploadForm
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    Document,
    Submission,
    SubmissionFile,
    SubmissionImage,
    items_for_team,
)
from documents.portal import AUTOSAVE_CHOICES, TeamPortalMixin, autosave_seconds
from documents.review_changes import reopen_reviews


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


def _clean_answer(config, team, question, value):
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
        # is judged on the visible text, not on markup.
        visible = strip_tags(raw).strip()
    else:
        visible = raw
    if not visible:
        return None

    max_len = question.get("max_length") or config.max_length
    if max_len and len(visible) > max_len:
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
    elif qtype == "select" and raw not in {opt.get("key") for opt in question.get("options", [])}:
        raise AnswerRejected("Select a valid option.")
    return raw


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
    if question["type"] in DOCUMENT_FILE_QUESTION_TYPES:
        raise AnswerRejected("Upload a file for this question.")
    stored = _clean_answer(config, submission.team, question, value)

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
    submission.answers = answers
    submission.answer_revisions = {**submission.answer_revisions, question_id: revision}
    submission.save(update_fields=["answers", "answer_revisions"])
    return SaveResult(now, revision, conflict, previous if conflict else None)


def _file_question(config, question_id):
    question = _find_question(config, question_id)
    if question is None or question["type"] not in DOCUMENT_FILE_QUESTION_TYPES:
        raise AnswerRejected("Unknown question.")
    return question


def _touch_revision(submission, question_id):
    revision = timezone.now().isoformat()
    submission.answer_revisions = {**submission.answer_revisions, question_id: revision}
    submission.save(update_fields=["answer_revisions"])
    return revision


def upload_answer_file(submission, question_id, upload):
    """Keep ``upload`` as the draft file of the file question ``question_id`` (replacing an
    earlier one) after checking its format and size. Returns ``(SubmissionFile, revision)``."""
    config = submission.document
    question = _file_question(config, question_id)
    form = DocumentFileUploadForm(
        files={"file": upload},
        question_type=question["type"],
        formats=config.file_formats,
        max_mb=config.max_file_mb,
    )
    if not form.is_valid():
        raise AnswerRejected(" ".join(form.errors.get("file", ["Invalid file."])))
    upload.seek(0)
    SubmissionFile.objects.filter(submission=submission, question_id=question_id).delete()
    stored = SubmissionFile.objects.create(
        submission=submission, question_id=question_id, file=upload, original_name=upload.name
    )
    return stored, _touch_revision(submission, question_id)


def remove_answer_file(submission, question_id):
    """Drop the draft file of ``question_id``; the revision of the question. A file a submitted
    version refers to stays in storage for that version."""
    _file_question(submission.document, question_id)
    SubmissionFile.objects.filter(submission=submission, question_id=question_id).delete()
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
    document's penalty. ``share`` (when not ``None``) sets ``Submission.public``. Submitting a
    draft that equals the last version again (a double click) adds no version. A newer version
    (not the first) hands the reviews on it back to their reviewers (``reopen_reviews``)."""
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
    late = submission.is_late(config, at=now)
    if late:
        submission.late = True
        submission.penalty_percent = max(submission.penalty_percent, config.late_penalty_percent)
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


#: "100-200 words", "100 to 200 words" (also with an en or em dash) in a question's title.
_WORD_RANGE_RE = re.compile(r"(\d+)\s*(?:-|\u2013|\u2014|to)\s*(\d+)\s*words?", re.IGNORECASE)


def _is_answered(entry):
    if entry["type"] in DOCUMENT_FILE_QUESTION_TYPES:
        return bool(entry["file"])
    return entry["answer"] not in ("", None, [])


def _file_info(config, team, pk, entry, tournament):
    """What the upload widget shows of a question: the draft file (``None`` without one) and the
    formats and size it accepts."""
    stored = entry["file"]
    info = None
    if stored is not None:
        try:
            size = stored.file.size
        except OSError:
            size = None
        info = {
            "name": stored.original_name,
            "size": size,
            "url": reverse(
                "portal:answer_file",
                kwargs={"slug": tournament.slug, "team_pk": team.pk, "pk": pk},
            )
            + f"?question_id={entry['question_id']}",
        }
    max_bytes, extensions = DocumentFileUploadForm(
        question_type=entry["type"], formats=config.file_formats, max_mb=config.max_file_mb
    ).limits()
    return {"info": info, "max_bytes": max_bytes, "extensions": extensions}


def prepare_form_blocks(config, team, tournament, blocks):
    """``blocks`` (from ``render_blocks``) with what the form page needs on top: per question
    ``answered``, ``word_range`` (from a title such as "100-200 words"), ``scale_values`` and
    ``upload``; per block ``answered_count``, ``total`` and ``complete`` (every required
    question answered, and something answered), the outline's tick and "2/4"."""
    for block in blocks:
        questions = [q for q in block["questions"] if q["type"] != "explanationOnly"]
        for entry in block["questions"]:
            entry["answered"] = _is_answered(entry)
            if entry["type"] == "input":
                found = _WORD_RANGE_RE.search(entry["title"])
                entry["word_range"] = (int(found[1]), int(found[2])) if found else None
            elif entry["type"] == "scale":
                scale = entry.get("scale") or {}
                entry["scale_values"] = list(range(scale.get("least", 1), scale.get("most", 5) + 1))
            elif entry["type"] in DOCUMENT_FILE_QUESTION_TYPES:
                entry["upload"] = _file_info(config, team, config.pk, entry, tournament)
        required = [q for q in questions if q.get("required")]
        block["answered_count"] = sum(q["answered"] for q in questions)
        block["total"] = len(questions)
        block["complete"] = bool(block["answered_count"]) and all(q["answered"] for q in required)
    return blocks


def render_item_description(config, team, tournament):
    """The document's description with every attached Cabinet file linked to the team's own
    portal download."""
    from django.utils.safestring import mark_safe

    def swap(match):
        return reverse(
            "portal:cabinet_file",
            kwargs={
                "slug": tournament.slug,
                "team_pk": team.pk,
                "file_pk": int(match.group(1)),
            },
        )

    return mark_safe(CABINET_LINK_RE.sub(swap, config.description or ""))


class DocumentFormView(TeamPortalMixin, View):
    """Team-facing document page: ``config.blocks`` with the team's live draft, read-only (no
    form controls at all -- not a client-side ``disabled`` attribute) when not editable. The
    page only reads; answers are saved through ``documents.portal_api``."""

    http_method_names = ["get", "head", "options"]
    portal_tab = "documents"
    template_name = "portal/document.html"

    def _config(self):
        return get_object_or_404(items_for_team(self.team, on=True), pk=self.kwargs["pk"])

    def _portal_url(self, name):
        kwargs = {
            "slug": self.tournament.slug,
            "team_pk": self.team.pk,
            "pk": self.kwargs["pk"],
        }
        return reverse(name, kwargs=kwargs)

    def _document(self, config):
        # The Submission row is made the first time the team opens the page for writing.
        if self.tournament.is_archived:
            # Archived: no writes, so no row. An unsaved default stands in (nothing submitted).
            existing = Submission.objects.filter(team=self.team, document=config).first()
            return existing or Submission(team=self.team, document=config)
        document, _created = Submission.objects.get_or_create(team=self.team, document=config)
        return document

    def get(self, request, *args, **kwargs):
        config = self._config()
        document = self._document(config)
        editable = not self.tournament.is_archived and (
            self.staff_can(Cap.DOCS_CONFIGURE) or document.is_editable(config)
        )
        if not document.is_editable(config) and document.is_late(config):
            # Shut for teams since the deadline passed; staff still edit (View as team banner).
            self.note_closed_for_teams(document.deadline or config.default_deadline)
        deadline = document.deadline or config.default_deadline
        return render(
            request,
            self.template_name,
            self.portal_context(
                config=config,
                document=document,
                editable=editable,
                upload_image_url=self._portal_url("portal:document_upload_image"),
                past_deadline=document.is_late(config),
                blocks=prepare_form_blocks(
                    config,
                    self.team,
                    self.tournament,
                    render_blocks(config, document),
                ),
                autosave_seconds=autosave_seconds(request.user),
                autosave_choices=AUTOSAVE_CHOICES,
                autosave_setting_url=reverse(
                    "portal:autosave_setting",
                    kwargs={"slug": self.tournament.slug, "team_pk": self.team.pk},
                ),
                answer_url=self._portal_url("portal:answer"),
                submit_url=self._portal_url("portal:submit"),
                share_url=self._portal_url("portal:share"),
                status=status_of(document),
                # What the deadline watch needs: the instant, the server's clock (the page
                # counts from it, not from the visitor's), and whether the page closes itself
                # at the deadline (only for someone who is refused after it).
                deadline_iso=deadline.isoformat() if deadline else "",
                server_now_iso=timezone.now().isoformat(),
                closes_at_deadline=bool(
                    editable
                    and deadline
                    and config.late_policy == Document.LatePolicy.CLOSED
                    and not self.staff_can(Cap.DOCS_CONFIGURE)
                ),
                description_html=render_item_description(config, self.team, self.tournament),
            ),
        )


class AnswerImageUploadView(TeamPortalMixin, View):
    """POST-only endpoint the rich-text editor's image button calls to upload one inline image
    for an ``input`` answer. Same portal gate as ``DocumentFormView`` and the upload rules of a
    ``picture`` question; returns ``{"url": ...}``, the ``documents:answer_image`` path keyed by
    the image's ``access_key``."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from documents.forms import AnswerImageUploadForm

        config = items_for_team(self.team, on=True).filter(pk=self.kwargs["pk"]).first()
        if config is None:
            return JsonResponse({"error": "Document submission is not enabled."}, status=404)
        document, _created = Submission.objects.get_or_create(team=self.team, document=config)
        if not self.staff_can(Cap.DOCS_CONFIGURE) and not document.is_editable(config):
            return JsonResponse(
                {"error": "This document submission is not currently editable."}, status=403
            )
        question_id = (request.POST.get("question_id") or "").strip()
        valid_qids = {
            question["question_id"]
            for block in config.blocks
            for question in block.get("questions", [])
            if question.get("type") == "input"
        }
        if question_id not in valid_qids:
            return JsonResponse({"error": "Unknown question."}, status=400)

        form = AnswerImageUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({"error": " ".join(form.errors.get("file", []))}, status=400)

        image = SubmissionImage.objects.create(
            submission=document, question_id=question_id, file=form.cleaned_data["file"]
        )
        url = reverse(
            "documents:answer_image",
            kwargs={"slug": self.tournament.slug, "key": image.access_key},
        )
        return JsonResponse({"url": url})
