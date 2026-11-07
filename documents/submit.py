"""Document submission: team-facing form + host config builder.

Source CMS surface: ``/api/document``, ``/document``, ``/admin/:id/documents``
(host builder), plus team-facing pages reachable from ``mypage``. Migration
plan Phase 4/5, section "C. Document submission".

``Reviewer`` (the reviewer-account grant) and
``Review`` (one reviewer's submitted scores) are also
defined here -- the *account* half of review setup, independent of
where the rubric/scoring structure lives. Everything about the rubric
itself (blocks, questions, block-level assignment, scoring, the
reviewer-facing queue/form) lives in ``documents.review`` instead -- see
that module's docstring for the "CORRECTION" this session applied.

Source form config is a real JSON tree per league (``Competition.documents.
leagues[].blocks[]``), 8 question types (``input``/``select``/``scale``/
``picture``/``movie``/``pdf``/``zip``/``run`` -- ``run`` is review-only and
out of scope here; the remaining 7 apply to the team form). The source
enforces **zero** server-side answer/upload validation (a bare,
unauthenticated-shape total-overwrite PUT; ``multer`` with no ``limits``/
``fileFilter`` anywhere). Every validation rule in this module (required/
max_length/scale-range/select-membership answer checks, per-file-type
extension+size allowlists) is a deliberate hardening decision, not parity.

Host config builder note: the source ships an Angular block/question
editor (add/remove/reorder buttons + per-type fields, not true
drag-and-drop despite the "drag-and-drop" shorthand used earlier in this
migration -- see `rcj-rescue-cms-1/views/document/form_editor.pug`).
``RescueDocumentConfigView`` now ships a scoreboard-native equivalent
(``templates/rescue/document_config.html`` +
``static/js/rescue_document_builder.js``): add/remove/reorder blocks and
questions, per-question-type fields (max_length/scale/select options),
with a raw-JSON "Edit as JSON" fallback for power users -- matching
the source's structural feature set minus i18n (scoreboard is single-
language throughout), rich-text Quill editing (plain text, matching
every other form in this app), and the color-picker/notifications/
template-library sections (decorative, not structural). The server-side
contract is unchanged: ``blocks`` is still one JSON field validated by
``validate_blocks_shape`` on save, regardless of which editing mode
produced it.
"""

import hashlib
import re

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models, transaction
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.views.generic import View

from core.archive import lock_tournament
from core.mixins import TournamentScopedMixin
from core.models import League
from core.richtext import sanitize_answer_html
from core.roles import Cap
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    Document,
    Submission,
    SubmissionFile,
    SubmissionImage,
    items_for_team,
)
from documents.portal import TeamPortalMixin


def _require_rescue_league(league):
    """Duplicated from ``rescue/views.py`` (3 lines) rather than imported --
    importing ``rescue.views`` here would pull its whole ``rescue.forms``/
    ``rescue.models`` import chain into this module's *top-level* import,
    which is exactly the ordering ``rescue.models``' bottom deferred-import
    of this module relies on staying simple. See the deferred-import note
    below the model classes for the full story.
    """
    if league.league_type != League.Type.RESCUE:
        raise Http404
    return league


def choice_options(question, team=None):
    """The options of a ``choice`` question as ``team`` sees them: an option imported from the
    team list (it has a ``team_id``) is left out for that team itself when the question says a
    team cannot choose its own team. Options typed by hand are never left out."""
    options = question.get("options") or []
    if team is not None and question.get("exclude_own_team"):
        return [o for o in options if o.get("team_id") != team.pk]
    return list(options)


def choice_keys(answer):
    """The option keys a stored ``choice`` answer holds (always a list; blank gives ``[]``)."""
    if isinstance(answer, list):
        return [k for k in answer if k]
    return [answer] if answer else []


def choice_labels(question, answer):
    """The labels of the options a stored ``choice`` answer picked, in the answer's order."""
    labels = {o.get("key"): o.get("label") for o in question.get("options") or []}
    return [labels.get(k, k) for k in choice_keys(answer)]


def _builder_can_load(blocks):
    """Whether ``rescue_document_builder.js`` can seed from ``blocks``.

    ``rescue_review_builder.js`` reads blocks the same way, so the review
    config page (``documents.review``) uses this guard too.

    The builder reads ``block_id`` on every block and ``question_id`` on
    every entry of a ``questions`` list. A ``null`` there throws and the
    builder starts empty; other non-objects load as blank entries. A
    ``questions`` value that is not a list loads as ``[]``, so the next
    save would silently drop that block's saved questions. This guard
    rejects every non-object block or question and every non-list
    ``questions``, which covers all three. Other shape errors still load
    and stay visible for the host to fix."""
    return isinstance(blocks, list) and all(
        isinstance(block, dict)
        and isinstance(block.get("questions"), list)
        and all(isinstance(question, dict) for question in block["questions"])
        for block in blocks
    )


# ---------------------------------------------------------------------------
# Team portal: document submission form
# ---------------------------------------------------------------------------


def _render_blocks(config, document, errors=None, answers=None):
    """Flatten ``config.blocks`` + the team's current answers/files/errors
    into template-friendly dicts -- Django templates cannot index a dict by
    a variable key (``document.answers[question.question_id]``), so this
    denormalizes ``answer``/``file``/``errors`` onto each question here.
    ``answers`` overrides ``document.answers`` (the rejected POST's
    sanitized answers, so a 400 re-render keeps what the team typed)."""
    errors = errors or {}
    if answers is None:
        answers = document.answers
    files_by_qid = {f.question_id: f for f in document.files.all()} if document.pk else {}
    rendered = []
    for block in config.blocks:
        questions = []
        for question in block.get("questions", []):
            qid = question["question_id"]
            entry = {
                **question,
                "answer": answers.get(qid, ""),
                "file": files_by_qid.get(qid),
                "errors": errors.get(qid) or [],
            }
            if question.get("type") == "choice":
                team = document.portal.team if document.portal_id else None
                entry["options"] = choice_options(question, team)
                entry["picked"] = choice_keys(entry["answer"])
                entry["picked_labels"] = choice_labels(question, entry["answer"])
                entry["pick_many"] = (question.get("max_choices") or 1) > 1
            questions.append(entry)
        rendered.append({**block, "questions": questions})
    return rendered


def render_version_blocks(config, document, version):
    """One kept version shaped like ``_render_blocks``, for hosts and reviewers. Each file
    points at the live row of its question (that is what the review download URL takes);
    ``DocumentFileServeView`` swaps in the version's storage object for ``?version=<pk>``."""
    live = {f.question_id: f for f in document.files.all()}
    blocks = []
    for block in config.blocks:
        questions = []
        for question in block.get("questions", []):
            qid = question["question_id"]
            entry = version.file_for(qid)
            rendered = {
                **question,
                "answer": version.answers.get(qid, ""),
                "file": (
                    {"pk": live[qid].pk, "original_name": entry["original_name"]}
                    if entry and qid in live
                    else None
                ),
                "errors": [],
            }
            if question.get("type") == "choice":
                rendered["picked_labels"] = choice_labels(question, rendered["answer"])
            questions.append(rendered)
        blocks.append({**block, "questions": questions})
    return blocks


def saved_message(tournament, deadline, marked_late, now, zone=""):
    """The flash after a save with content (U010): late, before the deadline, or neutral."""
    if marked_late:
        return "Saved after the deadline \u2013 marked as late."
    if deadline is None:
        return "Saved \u2013 changes can still be made."
    if deadline < now:  # staff editing after the deadline
        return "Saved."
    if zone:
        from documents.deadlines import deadline_text

        return (
            f"Saved \u2013 changes can be made until {deadline_text(deadline, zone, tournament)}."
        )
    return f"Saved \u2013 changes can be made until {format_deadline(tournament, deadline)}."


def format_deadline(tournament, deadline):
    """``2026-11-03 18:30 (Europe/Berlin)``: the deadline in the tournament's own zone."""
    from core.models import tournament_tz

    local = timezone.localtime(deadline, tournament_tz(tournament))
    return f"{local:%Y-%m-%d %H:%M} ({tournament.timezone})"


def _validate_answers(config, document, request):
    """Validate a POSTed answer set against ``config.blocks`` server-side --
    the source enforces none of this. Returns ``(answers, file_uploads,
    errors)``: ``answers`` is the new ``Submission.answers`` dict,
    ``file_uploads`` maps ``question_id -> validated UploadedFile`` ready to
    upsert, ``errors`` maps ``question_id -> [message, ...]``. When there are
    errors, ``answers`` holds what was posted (sanitized, including the
    rejected values) for re-rendering the form; it must not be saved."""
    from documents.forms import RescueDocumentFileUploadForm

    existing_file_qids = set(document.files.values_list("question_id", flat=True))
    answers = dict(document.answers)
    file_uploads = {}
    errors = {}

    for block in config.blocks:
        for question in block.get("questions", []):
            qid = question["question_id"]
            qtype = question["type"]
            required = bool(question.get("required"))

            if qtype == "explanationOnly":
                continue

            if qtype in DOCUMENT_FILE_QUESTION_TYPES:
                upload = request.FILES.get(qid)
                if upload is not None:
                    file_form = RescueDocumentFileUploadForm(
                        files={"file": upload},
                        question_type=qtype,
                        formats=config.file_formats,
                        max_mb=config.max_file_mb,
                    )
                    if file_form.is_valid():
                        file_uploads[qid] = file_form.cleaned_data["file"]
                    else:
                        errors[qid] = list(file_form.errors.get("file", ["Invalid file."]))
                elif required and qid not in existing_file_qids:
                    errors[qid] = ["This file is required."]
                continue

            if qtype == "choice":
                team = document.portal.team
                valid = {o["key"] for o in choice_options(question, team)}
                picked = list(dict.fromkeys(k for k in request.POST.getlist(qid) if k))
                if not picked:
                    answers.pop(qid, None)
                    # With no option to choose from there is nothing to require.
                    if required and valid:
                        errors[qid] = ["This field is required."]
                    continue
                answers[qid] = picked
                limit = question.get("max_choices") or 1
                if any(k not in valid for k in picked):
                    errors[qid] = ["Select a valid option."]
                elif len(picked) > limit:
                    errors[qid] = [
                        "Pick one."
                        if limit == 1
                        else f"Pick at most {limit} (you picked {len(picked)})."
                    ]
                continue

            raw = (request.POST.get(qid) or "").strip()
            if qtype == "input":
                raw = sanitize_answer_html(raw)
                # A blank rich-text editor still emits an empty wrapper
                # tag (e.g. "<p><br></p>") -- required/blank checks below
                # must key off the *visible* text, not raw markup.
                text_only = strip_tags(raw).strip()
            else:
                text_only = raw

            if not text_only:
                answers.pop(qid, None)
                if required:
                    errors[qid] = ["This field is required."]
                continue
            # Keep the posted (sanitized) value even if a check below rejects
            # it, so the 400 re-render does not lose the team's text.
            answers[qid] = raw

            max_len = question.get("max_length") or config.max_length
            if max_len and len(text_only) > max_len:
                errors[qid] = [f"Maximum length is {max_len} characters."]
                continue

            if qtype == "url":
                try:
                    URLValidator(schemes=["http", "https"])(raw)
                except ValidationError:
                    errors[qid] = ["Enter a full link starting with http:// or https://."]
                continue
            if qtype == "scale":
                scale = question.get("scale") or {}
                least, most = scale.get("least"), scale.get("most")
                try:
                    numeric = int(raw)
                except ValueError:
                    errors[qid] = ["Answer must be a whole number."]
                    continue
                if least is not None and most is not None and not (least <= numeric <= most):
                    errors[qid] = [f"Answer must be between {least} and {most}."]
                    continue
                answers[qid] = numeric
            elif qtype == "select":
                valid_keys = {opt.get("key") for opt in question.get("options", [])}
                if raw not in valid_keys:
                    errors[qid] = ["Select a valid option."]
                    continue
            # "input" is stored as the sanitized rich text set above
            # (static/js/rich_text_editor.js + core.richtext.sanitize_answer_html
            # -- see that module's docstring for why server-side sanitization
            # is mandatory here regardless of what the client editor's
            # toolbar can produce).

    return answers, file_uploads, errors


def _upload_digest(upload):
    """``(name, size, sha256)`` of an uploaded file; the file is left rewound."""
    digest = hashlib.sha256()
    upload.seek(0)
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    return upload.name, upload.size, digest.hexdigest()


def _file_matches(stored, digest):
    """Whether the kept ``SubmissionFile`` holds exactly the upload ``digest`` describes: the
    name, the size, then (only for an equal size) the bytes."""
    name, size, sha = digest
    if stored.original_name != name:
        return False
    try:
        if stored.file.size != size:
            return False
        check = hashlib.sha256()
        with stored.file.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                check.update(chunk)
    except OSError, ValueError:
        return False
    return check.hexdigest() == sha


def _is_repeat_hand_in(document, answers, digests):
    """Whether a POST repeats what is already saved: the same answers and, for every file
    sent, the very file that is kept. Such a POST is a double submit (V4-9)."""
    if not document.submitted_at or document.answers != answers:
        return False
    stored = {f.question_id: f for f in document.files.all()}
    return all(qid in stored and _file_matches(stored[qid], d) for qid, d in digests.items())


#: How the description editor writes an attached Cabinet file: a relative placeholder path that
#: survives sanitizing; the team page swaps it for the file's download link under the team token.
CABINET_LINK_RE = re.compile(r"/cabinet-file/(\d+)/")


def render_item_description(config, team, token, tournament):
    """The item's description with every attached Cabinet file linked through the team token."""
    from django.urls import reverse
    from django.utils.safestring import mark_safe

    def swap(match):
        return reverse(
            "rescue:team_cabinet_file",
            kwargs={
                "slug": tournament.slug,
                "team_pk": team.pk,
                "token": token,
                "file_pk": int(match.group(1)),
            },
        )

    return mark_safe(CABINET_LINK_RE.sub(swap, config.description or ""))


class RescueDocumentFormView(TeamPortalMixin, View):
    """Team-facing document submission form. GET renders ``config.blocks``
    with the team's current answers, read-only (no form controls at all --
    not a client-side ``disabled`` attribute) when not editable. POST
    validates required/max_length/scale-range/select-membership server-side
    and upserts file answers."""

    template_name = "rescue/document_portal.html"

    @property
    def item(self):
        """``"document"`` for Rescue, else the pk of the soccer hand-in item."""
        return self.kwargs.get("item", Document.Kind.DOCUMENT)

    def _config(self):
        if self.item == Document.Kind.DOCUMENT:
            config = get_object_or_404(
                Document,
                league=self.team.league,
                enabled=True,
                kind=Document.Kind.DOCUMENT,
            )
        else:
            # Anything of the team's own league (as before), and the wider items for its sport
            # or for everyone (P-M3).
            config = get_object_or_404(
                Document.objects.filter(
                    models.Q(league=self.team.league)
                    | models.Q(pk__in=items_for_team(self.team, on=True).values("pk")),
                    enabled=True,
                ),
                pk=self.item if str(self.item).isdigit() else 0,
            )
        if config.requirement == Document.Requirement.OFF:
            raise Http404
        return config

    def _done_url(self):
        if self.item == Document.Kind.DOCUMENT:
            return reverse(
                "rescue:team_document",
                kwargs={
                    "slug": self.tournament.slug,
                    "team_pk": self.team.pk,
                    "token": self.portal_token,
                },
            )
        return reverse(
            "materials:team_material",
            kwargs={
                "slug": self.tournament.slug,
                "team_pk": self.team.pk,
                "token": self.portal_token,
                "item": self.item,
            },
        )

    def _upload_image_url(self):
        if self.item == Document.Kind.DOCUMENT:
            name, extra = "rescue:team_document_upload_image", {}
        else:
            name, extra = "materials:team_material_upload_image", {"item": self.item}
        return reverse(
            name,
            kwargs={
                "slug": self.tournament.slug,
                "team_pk": self.team.pk,
                "token": self.portal_token,
                **extra,
            },
        )

    def _document(self, config):
        # Lazily create the Submission row itself (not just the
        # TeamPortal, already guaranteed by TeamPortalMixin) the
        # first time this team's portal document page is visited.
        if self.request.method != "POST" and self.tournament.is_archived:
            # Archived: no writes, so no row. An unsaved default stands in (nothing submitted).
            existing = Submission.objects.filter(portal=self.profile, document=config).first()
            return existing or Submission(portal=self.profile, document=config)
        document, _created = Submission.objects.get_or_create(portal=self.profile, document=config)
        return document

    def get(self, request, *args, **kwargs):
        config = self._config()
        document = self._document(config)
        editable = not self.tournament.is_archived and (
            self.staff_can(Cap.DOCS_CONFIGURE) or document.is_editable(config)
        )
        return self._render(request, config, document, editable=editable)

    def post(self, request, *args, **kwargs):
        config = self._config()
        document = self._document(config)
        if not self.staff_can(Cap.DOCS_CONFIGURE) and not document.is_editable(config):
            return HttpResponseForbidden("This document submission is not currently editable.")

        answers, file_uploads, errors = _validate_answers(config, document, request)
        if not errors and not answers and not file_uploads and not document.files.exists():
            # A completely blank form is not a hand-in: nothing is saved (an emptied form
            # must not wipe an earlier hand-in either).
            if document.submitted_at:
                messages.info(
                    request,
                    "Nothing saved \u2013 the form was empty, so your earlier hand-in is kept.",
                )
            else:
                messages.info(request, "Nothing entered yet \u2013 this hand-in is still missing.")
            return redirect(self._done_url())
        if errors:
            return self._render(
                request,
                config,
                document,
                editable=True,
                errors=errors,
                answers=answers,
                status=400,
            )

        # What each upload holds, worked out before any lock is taken (a movie is large).
        digests = {qid: _upload_digest(upload) for qid, upload in file_uploads.items()}
        now = timezone.now()
        deadline = document.deadline or config.default_deadline
        marked_late = False
        with transaction.atomic():
            # Tournament first (and the archive re-checked on it), then this team's document:
            # a double click, or two tabs, queue here and the second sees the first's save.
            lock_tournament(self.tournament.pk)
            document = Submission.objects.select_for_update().get(pk=document.pk)
            if _is_repeat_hand_in(document, answers, digests):
                # The same hand-in again (a double submit): already saved, nothing to add.
                late = document.late and document.is_late(config, at=now)
                messages.success(
                    request,
                    saved_message(self.tournament, deadline, late, now, config.deadline_zone),
                )
                return redirect(self._done_url())
            fields = ["answers", "submitted_at"]
            staff = self.staff_can(Cap.DOCS_CONFIGURE)
            if document.submitted_at and not document.versions.exists():
                # A hand-in saved before versions were kept: keep it as the first version.
                document.record_version(late=document.late, at=document.submitted_at)
            # A hand-in after the deadline is accepted (``accept_late``) and marked late,
            # with the host's penalty if any. Staff edits are never marked late.
            if not staff and document.is_late(config, at=now):
                marked_late = True
                document.late = True
                document.penalty_percent = max(
                    document.penalty_percent, config.late_penalty_percent
                )
                fields += ["late", "penalty_percent"]
            document.answers = answers
            document.submitted_at = now
            document.save(update_fields=fields)
            stored = {f.question_id: f for f in document.files.all()}
            for qid, upload in file_uploads.items():
                if qid in stored and _file_matches(stored[qid], digests[qid]):
                    continue  # the very file already kept: no delete and re-create
                SubmissionFile.objects.filter(submission=document, question_id=qid).delete()
                upload.seek(0)
                SubmissionFile.objects.create(
                    submission=document, question_id=qid, file=upload, original_name=upload.name
                )
            # Who saved it, when known: staff, or the signed-in contact in account mode (V4-26).
            known = request.user.is_authenticated and (staff or self.portal_token == "account")
            document.record_version(
                saved_by=request.user if known else None,
                late=document.is_late(config, at=now),
                at=now,
            )

        messages.success(
            request,
            saved_message(self.tournament, deadline, marked_late, now, config.deadline_zone),
        )
        return redirect(self._done_url())

    def _render(
        self, request, config, document, *, editable, errors=None, answers=None, status=200
    ):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
                "portal_token": self.portal_token,
                "config": config,
                "document": document,
                "editable": editable,
                "upload_image_url": self._upload_image_url(),
                "past_deadline": document.is_late(config),
                "blocks": _render_blocks(config, document, errors, answers),
                "description_html": render_item_description(
                    config, self.team, self.portal_token, self.tournament
                ),
            },
            status=status,
        )


class RescueDocumentAnswerImageUploadView(TeamPortalMixin, View):
    """POST-only endpoint the rich-text editor's image button/drag-drop/
    paste calls to upload one inline image for an ``input``-type answer
    (``static/js/rich_text_editor.js``). Mirrors the source CMS's
    ``document/form.js`` ``imageUpload`` handler posting to ``/api/
    document/files/usercontent/:teamId/:token`` -- same team-portal-token
    gate as ``RescueDocumentFormView`` (including the host override), same
    upload validation rules as a ``picture``-type question
    (``RescueDocumentAnswerImageUploadForm``). Returns ``{"url": ...}`` on
    success for the client to insert into the Quill delta, matching the
    source's ``res.url`` contract -- the URL is the relative
    ``RescueDocumentAnswerImageView`` capability path (keyed by the image's
    ``access_key``), never a MEDIA_URL path and never the portal token."""

    def post(self, request, *args, **kwargs):
        from documents.forms import RescueDocumentAnswerImageUploadForm

        item = self.kwargs.get("item", Document.Kind.DOCUMENT)
        if item == Document.Kind.DOCUMENT:
            config = Document.objects.filter(
                league=self.team.league, enabled=True, kind=Document.Kind.DOCUMENT
            ).first()
        else:
            config = (
                Document.objects.filter(
                    models.Q(league=self.team.league)
                    | models.Q(pk__in=items_for_team(self.team, on=True).values("pk")),
                    enabled=True,
                )
                .filter(pk=item if str(item).isdigit() else 0)
                .first()
            )
        if config is None:
            return JsonResponse({"error": "Document submission is not enabled."}, status=404)
        document, _created = Submission.objects.get_or_create(portal=self.profile, document=config)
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

        form = RescueDocumentAnswerImageUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({"error": " ".join(form.errors.get("file", []))}, status=400)

        image = SubmissionImage.objects.create(
            submission=document, question_id=question_id, file=form.cleaned_data["file"]
        )
        url = reverse(
            "rescue:document_answer_image",
            kwargs={"slug": self.tournament.slug, "key": image.access_key},
        )
        return JsonResponse({"url": url})


class RescueDocumentAnswerImageView(TournamentScopedMixin, View):
    """Serve one inline answer image by its unguessable ``access_key``.

    The same stored answer HTML is shown to the team (portal token), hosts
    and reviewers (session; reviewers may have no tournament membership),
    so the URL itself is the capability: no session/visibility gate, and
    no portal token embedded in the HTML (reviewers would otherwise hold an
    edit token). A direct MEDIA_URL link would not work in production (no
    media route outside DEBUG). The key must belong to an image in this
    URL's tournament; anything else 404s."""

    def get(self, request, *args, **kwargs):
        image = get_object_or_404(
            SubmissionImage,
            access_key=kwargs["key"],
            submission__portal__team__league__tournament=self.tournament,
        )
        try:
            return FileResponse(image.file.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Answer image is missing from storage.") from exc
