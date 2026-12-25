"""The judge's side of a score form, one engine for document reviews and interview scores: the
form's context, and the views that save, submit, declare a conflict and ask for a reopen.

An app gives a ``SheetMixin`` that says whose sheet of what a URL is, and mixes it into each view
here. The form is ``documents/_review_scores.html`` with ``review_form.js``: a save posts
``{kind, key, value}`` for one field, a submit answers ``{missing: [...]}`` (400) or
``{submitted_at, next_url}``. Only one judge writes a sheet, and a submitted one is final until an
organizer reopens it. Every write runs under the tournament lock (an archived one answers 423)."""

import json

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.generic import View

from core.archive import locks_tournament
from core.concurrency import FORM_STALE, field_tokens, token_matches
from core.web.toasts import toast
from documents.models.judging import JudgeSheet
from documents.review_todo import neighbours, next_unfinished
from documents.scoring import allowed_scores

COMMENT_MAX_LENGTH = 5000
REASON_MAX_LENGTH = 300
CONFLICT_DECLARED_MESSAGE = "You declared a conflict with this team."


class SheetRejected(Exception):
    """A save the server refuses; the message is shown to the judge."""


def _revisions(sheet) -> dict:
    """A token per saved score and comment: the form autosaves each field on its own."""
    return field_tokens(
        sheet,
        {
            **{f"q:{key}": value for key, value in sheet.scores.items()},
            **{f"c:{key}": value for key, value in sheet.comments.items()},
        },
    )


def _refuse(message) -> JsonResponse:
    transaction.set_rollback(True)  # a sheet created by this request is not kept
    return JsonResponse({"error": message}, status=409)


def _questions(blocks) -> list[tuple]:
    return [(block, question) for block in blocks for question in block.questions.all()]


def _apply_item(sheet, blocks, kind, key, value) -> None:
    """Apply one change to ``sheet`` in memory: ``kind="score"`` sets or, for an empty ``value``,
    removes the score of question ``key``; ``kind="comment"`` does the same for the comment of
    section ``key`` (or ``"overall"``). Anything outside the judge's ``blocks`` raises
    ``SheetRejected``."""
    if kind == "score":
        question = next((q for _block, q in _questions(blocks) if str(q.pk) == key), None)
        if question is None:
            raise SheetRejected("This is not a question you review.")
        if value is None or (isinstance(value, str) and not value.strip()):
            sheet.scores.pop(key, None)
            return
        if isinstance(value, bool) or not (
            isinstance(value, int)
            or (isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) < 10)
        ):
            raise SheetRejected("Score must be a whole number.")
        points = int(value)
        allowed = allowed_scores(question)
        if points not in allowed:
            raise SheetRejected(f"Score must be between {allowed[0]} and {allowed[-1]}.")
        sheet.scores[key] = points
    elif kind == "comment":
        if key != "overall" and key not in {str(block.pk) for block in blocks}:
            raise SheetRejected("This is not a section you review.")
        value = "" if value is None else value
        if not isinstance(value, str):
            raise SheetRejected("A comment is text.")
        if len(value) > COMMENT_MAX_LENGTH:
            raise SheetRejected(f"A comment can be at most {COMMENT_MAX_LENGTH} characters.")
        if value.strip():
            sheet.comments[key] = value
        else:
            sheet.comments.pop(key, None)
    else:
        raise SheetRejected("Unknown kind of change.")


class SheetMixin:
    """Whose sheet of what the URL names. An app's mixin answers these; ``self.team`` is the
    team scored."""

    sheet_model: type[JudgeSheet]
    #: What the messages call the sheet: "review" or "score".
    noun: str

    def check_assigned(self, *, declared_ok=False) -> None:
        """Refuse (403 or 404) a caller who may not score the team, which a conflict they
        declared themselves forbids too unless ``declared_ok``."""
        raise NotImplementedError

    def sheet_key(self) -> dict:
        """The fields that name the caller's sheet of the team."""
        raise NotImplementedError

    def blocks(self) -> list:
        """The rubric sections the caller scores, with their questions."""
        raise NotImplementedError

    def todo(self) -> list:
        """The rows of the caller's to-do list this sheet is one of."""
        raise NotImplementedError

    def list_url(self) -> str:
        """The caller's to-do list."""
        raise NotImplementedError

    def sheet_url(self, page="") -> str:
        """The score form, or its ``page`` (``save``, ``submit``, ``conflict``, ``ask_reopen``)."""
        raise NotImplementedError

    def reopen_request(self) -> tuple:
        """What the organizers are told when the caller asks for a reopen, and which users."""
        raise NotImplementedError

    def stamp(self, sheet, body, *, submitting) -> str:
        """Record on ``sheet`` what else a save or a submit says; a text refuses it (409)."""
        return ""


class SheetFormView(SheetMixin, View):
    """The score form of one team: a score bar per rubric question, a comment per section and an
    overall comment. Opening it writes nothing; the first save makes the sheet."""

    template_name: str

    def get(self, request, *args, **kwargs):
        self.check_assigned()
        key = self.sheet_key()
        sheet = self.sheet_model.objects.filter(**key).first() or self.sheet_model(**key)
        todo = self.todo()
        before, after = neighbours(todo, self.team.pk)
        unfinished = next_unfinished(todo, after_team_id=self.team.pk)
        questions = [
            {"question": q, "block": block, "value": sheet.scores.get(str(q.pk), "")}
            for block, q in _questions(self.blocks())
        ]
        context = {
            "tournament": self.tournament,
            "team": self.team,
            "review": sheet,
            "review_revisions": _revisions(sheet),
            "questions": questions,
            "scored": sum(1 for row in questions if row["value"] != ""),
            "total_questions": len(questions),
            "back_url": self.list_url(),
            "prev_url": before.url if before else None,
            "next_url": after.url if after else None,
            "next_unfinished_url": unfinished.url if unfinished else None,
            "save_url": self.sheet_url("save"),
            "submit_url": self.sheet_url("submit"),
            "conflict_url": self.sheet_url("conflict"),
            "ask_reopen_url": self.sheet_url("ask_reopen"),
        }
        return render(request, self.template_name, {**context, **self.page_context(sheet)})

    def page_context(self, sheet) -> dict:
        """What only this app's form shows."""
        raise NotImplementedError


class _SheetWriteView(SheetMixin, View):
    """A JSON write on the caller's draft sheet, locked or created: 409 once it is submitted."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        self.check_assigned()
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            body = None
        try:
            with transaction.atomic():
                sheet, _created = self.sheet_model.objects.select_for_update().get_or_create(
                    **self.sheet_key()
                )
                if sheet.submitted_at:
                    message = f"This {self.noun} was submitted. Ask an organizer to reopen it."
                    return JsonResponse({"error": message}, status=409)
                return self.write(sheet, body if isinstance(body, dict) else None)
        except SheetRejected as exc:
            return JsonResponse({"error": str(exc)}, status=400)

    def write(self, sheet, body) -> JsonResponse:
        """``body``: the JSON object posted, None when it is not one."""
        raise NotImplementedError


class SheetSaveView(_SheetWriteView):
    """One score or comment, saved as the judge works. Refused when that field was saved
    elsewhere since the page was shown, unless the value is the saved one already (a retry whose
    response was lost)."""

    def write(self, sheet, body):
        if not body:
            raise SheetRejected("Could not read the request.")
        if refusal := self.stamp(sheet, body, submitting=False):
            return _refuse(refusal)
        blocks = self.blocks()
        kind, key = body.get("kind"), str(body.get("key", ""))
        field = ("q:" if kind == "score" else "c:") + key
        before = _revisions(sheet).get(field, "")
        _apply_item(sheet, blocks, kind, key, body.get("value"))
        after = _revisions(sheet).get(field, "")
        if (
            ("revision" in body or "X-CSRFToken" in self.request.headers)
            and before != after
            and not token_matches(before, body.get("revision"))
        ):
            return _refuse(FORM_STALE)
        sheet.save()
        questions = _questions(blocks)
        scored = sum(1 for _block, q in questions if str(q.pk) in sheet.scores)
        return JsonResponse(
            {"saved": True, "scored": scored, "total": len(questions), "revision": after}
        )


class SheetSubmitView(_SheetWriteView):
    """Submit the sheet: every required question must be scored, and the page must have shown
    every saved score and comment."""

    def write(self, sheet, body):
        if refusal := self.stamp(sheet, body or {}, submitting=True):
            return _refuse(refusal)
        if body is None or not self._is_current(sheet, body):
            return _refuse(FORM_STALE)
        missing = [
            {"question_id": str(q.pk), "title": q.title, "block_title": block.title}
            for block, q in _questions(self.blocks())
            if q.required and str(q.pk) not in sheet.scores
        ]
        if missing:
            transaction.set_rollback(True)  # a sheet created by this request is not kept
            return JsonResponse({"missing": missing}, status=400)
        sheet.submitted_at = timezone.now()
        sheet.save()
        following = next_unfinished(self.todo(), after_team_id=self.team.pk)
        return JsonResponse(
            {
                "submitted_at": sheet.submitted_at.isoformat(),
                "next_url": following.url if following else self.list_url(),
            }
        )

    def _is_current(self, sheet, body) -> bool:
        if "revisions" not in body and "X-CSRFToken" not in self.request.headers:
            return True  # a direct caller without a rendered page
        return body.get("revisions") == _revisions(sheet)


class SheetConflictView(SheetMixin, View):
    """The judge declares a conflict with the team: it leaves their list, their scores stop
    counting and only an organizer can clear it. The sheet is made if there is none."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        self.check_assigned(declared_ok=True)
        reason = request.POST.get("reason", "").strip()
        if not reason or len(reason) > REASON_MAX_LENGTH:
            messages.error(request, f"Say why in at most {REASON_MAX_LENGTH} characters.")
            return redirect(self.sheet_url())
        sheet, _created = self.sheet_model.objects.select_for_update().get_or_create(
            **self.sheet_key()
        )
        sheet.declare_conflict(reason)
        messages.success(request, f"Conflict declared. {self.team.name} is off your list.")
        return redirect(self.list_url())


class SheetAskReopenView(SheetMixin, View):
    """The judge asks the organizers to reopen their submitted sheet: in-app notice only, no
    email, once until it is reopened."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        self.check_assigned()
        sheet = self.sheet_model.objects.select_for_update().filter(**self.sheet_key()).first()
        if sheet is None or not sheet.submitted_at:
            messages.info(request, f"Only a submitted {self.noun} can be reopened.")
            return redirect(self.sheet_url())
        if sheet.reopen_requested_at is None:
            sheet.ask_reopen()
            toast(*self.reopen_request(), once="waiting")
        messages.success(request, "Organizers were told.")
        return redirect(self.sheet_url())
