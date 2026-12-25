"""The JSON endpoints behind a team's document page: save one answer, upload or remove one file,
and Submit. Same access as the page (``TeamPortalMixin``: a contact of the team, or staff via
View as team); every write runs under the tournament lock and is audited by the portal's
``audit_context``. What they do to the draft and to the submitted version is in
``documents.submit``."""

import json

from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views.generic import View

from core.archive import locks_tournament
from core.roles import Cap
from documents.file_serving import open_or_404, serve_file
from documents.forms import AnswerImageUploadForm
from documents.models import Submission, SubmissionFile, SubmissionImage, items_for_team
from documents.portal import TeamPortalMixin, answer_file_info
from documents.submit import (
    AnswerRejected,
    remove_answer_file,
    required_missing,
    save_answer,
    submit,
    upload_answer_file,
)


class Refused(AnswerRejected):
    """A write refused with a status of its own."""

    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _error(message, status=400):
    return JsonResponse({"error": message}, status=status)


class _DraftEndpoint(TeamPortalMixin, View):
    """A write on one document of the team: ``act`` does it on ``self.submission``, the locked
    row, once ``load`` found the document on and still open for editing. An ``AnswerRejected``
    from either is answered as ``{"error"}``."""

    http_method_names = ["post"]
    #: Whether the write is allowed after a closed deadline (a team switched off is still refused).
    when_closed = False

    @locks_tournament
    def post(self, request, *args, **kwargs):
        try:
            self.submission = self.load()
            return self.act(request)
        except AnswerRejected as exc:
            return _error(str(exc), getattr(exc, "status", 400))

    def act(self, request) -> JsonResponse:
        raise NotImplementedError

    def load(self) -> Submission:
        """The locked submission. Refuses with 404 when the document is not on for the team, and
        with 409 when it can no longer be edited (the deadline of a closed document passed, or
        the team is switched off; staff viewing as the team may still edit)."""
        config = items_for_team(self.team).filter(pk=self.kwargs["pk"]).first()
        if config is None:
            raise Refused("This document is not available.", 404)
        Submission.objects.get_or_create(team=self.team, document=config)
        submission = (
            Submission.objects.select_for_update()
            .select_related("document", "team")
            .get(team=self.team, document=config)
        )
        open_for_team = submission.enabled and (self.when_closed or submission.is_editable(config))
        if self.staff_can(Cap.DOCS_CONFIGURE) or open_for_team:
            return submission
        if submission.enabled:
            raise Refused("The deadline has passed. This document can no longer be changed.", 409)
        raise Refused("This document is not open for your team.", 409)

    @staticmethod
    def json_body(request):
        """The request's JSON object (empty body: ``{}``), or ``None`` when it is not one."""
        if request.content_type != "application/json":
            return None
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None


class AnswerView(_DraftEndpoint):
    """POST ``{"question_id", "value", "base_revision"}``: save one question of the draft. 200
    ``{"saved_at", "revision", "conflict", "current"}``; ``conflict`` is true when someone else
    saved that question since ``base_revision`` (this save still stands and ``current`` is the
    answer it replaced)."""

    def act(self, request):
        data = self.json_body(request) or {}
        question_id = data.get("question_id")
        if not isinstance(question_id, str) or "value" not in data:
            return _error("Send the question_id and its value.")
        base = data.get("base_revision")
        result = save_answer(
            self.submission,
            question_id,
            data.get("value"),
            base_revision=base if isinstance(base, str) else None,
        )
        return JsonResponse(
            {
                "saved_at": result.saved_at.isoformat(),
                "revision": result.revision,
                "conflict": result.conflict,
                "current": result.current,
            }
        )


class AnswerFileView(_DraftEndpoint):
    """POST multipart ``question_id`` and ``file``: keep the file as a draft answer (format, size
    and the question's number of files checked first). 200 ``{"id", "name", "size", "url",
    "view_url", "kind", "revision"}``. GET ``?question_id=&file=`` downloads that draft file,
    or with ``&inline=1`` shows it when the browser can."""

    http_method_names = ["get", "post"]

    def get(self, request, *args, **kwargs):
        question_id = request.GET.get("question_id")
        file_id = request.GET.get("file", "")
        if not question_id or not file_id.isdecimal():
            return _error("Name the question_id and the file.")
        if not items_for_team(self.team).filter(pk=self.kwargs["pk"]).exists():
            raise Http404
        stored = SubmissionFile.objects.filter(
            submission__team=self.team,
            submission__document__pk=self.kwargs["pk"],
            submission__document__league=self.team.league,
            question_id=question_id,
            pk=file_id,
        ).first()
        if stored is None:
            raise Http404
        file = open_or_404(stored.file)
        return serve_file(request, file, stored.file.name, stored.original_name)

    def act(self, request):
        question_id = request.POST.get("question_id")
        upload = request.FILES.get("file")
        if not question_id or upload is None:
            return _error("Send the question_id and a file.")
        stored, revision = upload_answer_file(self.submission, question_id, upload)
        info = answer_file_info(self.tournament, self.team, self.submission.document, stored)
        return JsonResponse({**info, "revision": revision})


class AnswerFileRemoveView(_DraftEndpoint):
    """POST ``{"question_id", "file_id"}``: remove that draft file. 200 ``{"revision"}``."""

    def act(self, request):
        data = self.json_body(request) or {}
        question_id = data.get("question_id")
        file_id = data.get("file_id")
        if not isinstance(question_id, str) or not isinstance(file_id, int):
            return _error("Send the question_id and the file_id.")
        revision = remove_answer_file(self.submission, question_id, file_id)
        return JsonResponse({"revision": revision})


class SubmitView(_DraftEndpoint):
    """POST ``{"share": bool}``: submit the draft, which is what reviewers see from then on.
    200 ``{"submitted_at", "late", "version"}``; 400 ``{"missing": [{"question_id", "title",
    "block_title"}]}`` while required answers are missing (nothing is submitted).
    ``{"check": true}`` submits nothing and answers 200 ``{"missing": [...]}``: what the Submit
    pop-up lists."""

    def act(self, request):
        data = self.json_body(request)
        if data is None:
            return _error("Send a JSON object.")
        share = data.get("share")
        if data.get("check") is True:
            return JsonResponse({"missing": required_missing(self.submission)})
        result = submit(
            self.submission,
            request.user if self.viewing_as_staff else None,
            share=share if isinstance(share, bool) else None,
        )
        if result.missing:
            return JsonResponse({"missing": result.missing}, status=400)
        return JsonResponse(
            {
                "submitted_at": result.submitted_at.isoformat(),
                "late": result.late,
                "version": result.version.pk,
            }
        )


class ShareView(_DraftEndpoint):
    """POST ``{"public": bool}``: the Share switch. Allowed at any time, also after a closed
    deadline; it only sets ``Submission.public`` (no version, never late). 200
    ``{"public": bool}``."""

    when_closed = True

    def act(self, request):
        public = (self.json_body(request) or {}).get("public")
        if not isinstance(public, bool):
            return _error('Send {"public": true or false}.')
        if self.submission.public != public:
            self.submission.public = public
            self.submission.save(update_fields=["public"])
        return JsonResponse({"public": public})


class AnswerImageUploadView(_DraftEndpoint):
    """POST ``question_id`` and ``file``: one inline image for an ``input`` answer's rich-text
    editor, with the upload rules of a ``picture`` question. 200 ``{"url": ...}``, the
    ``documents:answer_image`` path keyed by the image's ``access_key``."""

    def act(self, request):
        question_id = (request.POST.get("question_id") or "").strip()
        config = self.submission.document
        valid_qids = {
            question["question_id"]
            for block in config.blocks
            for question in block.get("questions", [])
            if question.get("type") == "input"
        }
        if question_id not in valid_qids:
            return _error("Unknown question.")
        form = AnswerImageUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return _error(" ".join(form.errors.get("file", [])))
        image = SubmissionImage.objects.create(
            submission=self.submission, question_id=question_id, file=form.cleaned_data["file"]
        )
        url = reverse(
            "documents:answer_image",
            kwargs={"slug": self.tournament.slug, "key": image.access_key},
        )
        return JsonResponse({"url": url})
