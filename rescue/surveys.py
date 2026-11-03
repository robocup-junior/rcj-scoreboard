"""Survey / Questionnaire: team-facing answer form + host builder.

Source CMS surface: ``/api/survey``, ``/admin/:id/survey`` (host builder),
team-facing pages reachable from ``mypage`` (``models/survey.js``,
``routes/api/survey.js``, ``public/javascripts/survey/form.js``). Migration
plan Phase 4/5, section "D. Survey / Questionnaire". Structurally this
mirrors ``rescue/documents.py`` closely (a host-authored JSON question tree
+ a team-facing answer form with deadline/lock gating) -- see that module's
docstring for the shared idioms (deferred forms.py import, raw-JSON-
textarea builder, read-only-omits-controls rendering).

Two behaviour changes vs. the source, both deliberate and plan-recorded:

* **Targeting fix**: the source matches a team against a survey via
  ``$or: [{league: team.league}, {team: team._id}]`` -- if a survey has
  *both* ``leagues`` and ``teams`` empty, that ``$or`` matches nothing,
  even when the survey is enabled. ``Survey.targets_team``/
  ``targeted_teams`` below treat "both empty" as "targets the whole
  tournament" instead -- the source shape is a footgun, not a feature.
* **teamVote answer storage**: the source stores a formatted display
  string (``"teamCode name"``, built client-side in
  ``public/javascripts/survey/form.js``) as the answer value -- fragile,
  and unusable for anything that needs the actual team later (the source
  itself never resolves it back to a Team). ``SurveyAnswer.answers``
  stores the chosen team's real string-encoded pk instead.

Question types (``models/survey.js``'s ``QUESTION_TYPES``):
``explanationOnly`` (no input), ``input`` (plain textarea -- the source's
rich-text Quill editor is a deliberate simplification, matching
``rescue/documents.py``'s same call), ``select`` (``options``
``{key, label}``), ``scale`` (``{least, most}``), ``file`` (single upload,
20 MB cap -- application-agnostic, unlike Documents' per-type allowlist,
because the source's survey file question has no declared type either;
20 MB comfortably covers the photo/PDF-sized attachments this question
type is used for in practice), ``teamVote`` (a ``<select>`` of teams,
storing the chosen team's real pk).

**No per-question ``required`` flag** -- unlike Documents' ``blocks``, the
source's ``questions`` schema (``models/survey.js``) has no ``required``
boolean at all. Every non-``explanationOnly`` question is therefore
treated as required for a *qualifying submission* here: a deliberate,
uniform hardening decision (the source enforces no server-side answer
validation whatsoever -- a bare unauthenticated-shape PUT), simpler than
inventing a toggle the source never had.

**teamVote candidate pool**: the source's Angular controller filters
``teamList.filter(t => t._id != teamId && q.teamVote.league.includes(t.league))``
-- if ``teamVote.league`` is unset (mongoose defaults it to ``[]``),
``.includes()`` is always false and *no* teams are offered, the same
"empty means nobody" footgun as top-level targeting. This module fixes it
the same way: ``teamvote_leagues`` set -> restrict to those leagues;
unset/empty -> every team in the tournament (excluding the answering team
itself), not zero teams.

Gating is three independent, server-validated conditions, mirroring
``rescue/documents.py``'s ``TeamDocument.is_editable`` split:
``opens_at`` (visibility -- the page itself renders a clean "opens on
<date>" state before this, fixing the source's own bug where only the API
enforced ``open``, not the page render, which showed a broken-looking
editable shell); ``deadline`` (write cutoff, hosts bypass); ``fixed``/
``allow_reedit`` (resubmission lock). ``SurveyAnswer.submitted_at`` records
"has ever been submitted" (drives the portal card's answered-or-not
badge) independently of ``fixed`` (source: ``models/survey.js``'s
``surveyAnswer.fixed`` starts false, the file-upload route
(``POST .../file/:questionId``) never touches it, only the full-answer
``PUT .../answer/...`` route sets it true) -- ``fixed`` is set on a
qualifying full submission *unless* ``allow_reedit``, at which point the
lock is permanently a no-op and every future submission stays writable.
"""

import json

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.models import League, Team
from core.roles import Cap
from core.storage import delete_storage_file_on_commit
from rescue.documents import (
    QUESTION_ID_MAX_LENGTH,
    UPLOAD_PATH_QUESTION_ID_CHARS,
    format_deadline,
)
from rescue.portal import TeamPortalMixin, TeamResourcesRequiredMixin

#: Mirrors ``models/survey.js``'s ``QUESTION_TYPES``.
SURVEY_QUESTION_TYPES = frozenset(
    {"explanationOnly", "input", "select", "scale", "file", "teamVote"}
)


def validate_questions_shape(questions):
    """Validate the shape of a ``Survey.questions`` JSON tree.

    Returns a list of human-readable error strings (empty = valid). Does
    not mutate ``questions``. Every question needs a unique string
    ``question_id`` + a ``type`` in ``SURVEY_QUESTION_TYPES`` + ``title``,
    plus type-specific shape (``scale`` needs ``scale.least < scale.most``,
    ``select`` needs a non-empty ``options`` array of ``{key, label}``,
    ``teamVote``'s optional ``teamvote_leagues`` must be a JSON array of
    league ids when present).

    Question ids are minted by whoever authors the JSON (a UUID hex is a
    good default) -- there is no rich client-side builder here, see this
    module's docstring. At most ``QUESTION_ID_MAX_LENGTH`` characters (the
    ``SurveyFileAnswer.question_id`` column width).
    """
    errors = []
    if not isinstance(questions, list):
        return ["questions must be a JSON array."]

    seen_ids = set()
    for i, question in enumerate(questions):
        prefix = f"Question {i + 1}"
        if not isinstance(question, dict):
            errors.append(f"{prefix}: must be a JSON object.")
            continue

        qid = question.get("question_id")
        if not qid or not isinstance(qid, str):
            errors.append(
                f"{prefix}: missing or invalid 'question_id' (must be a non-empty string)."
            )
        elif len(qid) > QUESTION_ID_MAX_LENGTH:
            errors.append(
                f"{prefix}: 'question_id' must be at most {QUESTION_ID_MAX_LENGTH} characters."
            )
        elif qid in seen_ids:
            errors.append(f"{prefix}: duplicate question_id '{qid}'.")
        else:
            seen_ids.add(qid)

        qtype = question.get("type")
        if qtype not in SURVEY_QUESTION_TYPES:
            errors.append(
                f"{prefix}: invalid 'type' {qtype!r} (must be one of {sorted(SURVEY_QUESTION_TYPES)})."
            )

        if not question.get("title") or not isinstance(question.get("title"), str):
            errors.append(f"{prefix}: missing or invalid 'title'.")

        description = question.get("description")
        if description is not None and not isinstance(description, str):
            errors.append(f"{prefix}: 'description' must be a string if set.")

        if qtype == "scale":
            scale = question.get("scale")
            if (
                not isinstance(scale, dict)
                or not isinstance(scale.get("least"), int)
                or not isinstance(scale.get("most"), int)
                or scale.get("least") >= scale.get("most")
            ):
                errors.append(
                    f"{prefix}: 'scale' questions require "
                    "{'least': int, 'most': int} with least < most."
                )

        if qtype == "select":
            options = question.get("options")
            if not isinstance(options, list) or not options:
                errors.append(f"{prefix}: 'select' questions require a non-empty 'options' array.")
            else:
                for k, option in enumerate(options):
                    if (
                        not isinstance(option, dict)
                        or not option.get("key")
                        or not option.get("label")
                    ):
                        errors.append(
                            f"{prefix}, option {k + 1}: requires non-empty 'key' and 'label'."
                        )

        if qtype == "teamVote":
            leagues = question.get("teamvote_leagues")
            if leagues is not None and (
                not isinstance(leagues, list) or not all(isinstance(x, int) for x in leagues)
            ):
                errors.append(
                    f"{prefix}: 'teamvote_leagues' must be a JSON array of league ids if set."
                )

    return errors


def survey_answer_file_path(instance, filename):
    """media/rescue-surveys/<tournament_id>/team/<team_id>/<question_id prefix>/<filename>

    See ``rescue.documents.UPLOAD_PATH_QUESTION_ID_CHARS``."""
    team = instance.answer.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return f"rescue-surveys/{team.league.tournament_id}/team/{team.id}/{qdir}/{filename}"


class Survey(models.Model):
    """One survey/questionnaire, targeted at some subset of a tournament's
    leagues/teams (or the whole tournament -- see this module's docstring
    for the "both empty" fix). ``questions`` is the question tree; see
    ``validate_questions_shape`` for its required shape."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="surveys"
    )
    leagues = models.ManyToManyField("core.League", blank=True, related_name="targeted_surveys")
    teams = models.ManyToManyField("core.Team", blank=True, related_name="targeted_surveys")
    name = models.CharField(max_length=200)
    top_description = models.TextField(blank=True, default="")
    enabled = models.BooleanField(default=False)
    opens_at = models.DateTimeField()
    deadline = models.DateTimeField()
    allow_reedit = models.BooleanField(default=False)
    questions = models.JSONField(default=list)

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Skips validation on Django's raw save() path; run the invariants
        # explicitly so malformed questions cannot persist programmatically.
        # Mirrors DocumentConfig.save()/clean().
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        errors = validate_questions_shape(self.questions)
        if errors:
            raise ValidationError({"questions": errors})
        if self.opens_at and self.deadline and self.opens_at >= self.deadline:
            raise ValidationError({"deadline": "Deadline must be after the opening time."})

    def is_open(self, *, at=None):
        return self.opens_at <= (at or timezone.now())

    def deadline_passed(self, *, at=None):
        return self.deadline < (at or timezone.now())

    def is_writable(self, *, at=None):
        at = at or timezone.now()
        return self.is_open(at=at) and not self.deadline_passed(at=at)

    def targets_team(self, team):
        """A team is targeted if its league is in ``leagues`` OR it is in
        ``teams`` directly -- OR, when both are empty, every team in the
        tournament (the source-bug fix, see module docstring)."""
        has_targets = self.leagues.exists() or self.teams.exists()
        if not has_targets:
            return team.league.tournament_id == self.tournament_id
        return (
            self.leagues.filter(pk=team.league_id).exists()
            or self.teams.filter(pk=team.pk).exists()
        )

    def targeted_teams(self):
        """Every team this survey is visible to, for the host answers-review
        table (including teams that haven't answered yet)."""
        has_targets = self.leagues.exists() or self.teams.exists()
        base = Team.objects.filter(league__tournament_id=self.tournament_id)
        if not has_targets:
            return base.order_by("league__abbrev", "name")
        return (
            base.filter(
                models.Q(league__in=self.leagues.all())
                | models.Q(pk__in=self.teams.values_list("pk", flat=True))
            )
            .distinct()
            .order_by("league__abbrev", "name")
        )


class SurveyAnswer(models.Model):
    """One team's answers to one survey. ``fixed`` is the resubmission
    lock (set on a qualifying full submit unless the survey allows
    re-editing); ``submitted_at`` independently records "has ever
    submitted" for the answered-or-not portal badge -- see module
    docstring for why these are separate fields."""

    survey = models.ForeignKey(Survey, on_delete=models.CASCADE, related_name="answers")
    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="survey_answers")
    fixed = models.BooleanField(default=False)
    answers = models.JSONField(default=dict)
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["survey", "team"], name="surveyanswer_one_per_team"),
        ]

    def __str__(self):
        return f"{self.team}'s answer to {self.survey}"


class SurveyFileAnswer(models.Model):
    """One uploaded file answering a ``file``-type question. Re-uploading
    the same question replaces (delete+recreate) rather than accumulating,
    mirroring ``rescue.documents.DocumentFile``."""

    answer = models.ForeignKey(SurveyAnswer, on_delete=models.CASCADE, related_name="files")
    question_id = models.CharField(max_length=64)
    file = models.FileField(upload_to=survey_answer_file_path)
    original_name = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["answer", "question_id"], name="surveyfileanswer_one_per_question"
            ),
        ]

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=SurveyFileAnswer)
def _delete_survey_file_answer(sender, instance, **kwargs):
    """Remove the storage object when a SurveyFileAnswer row is deleted
    (including the delete+recreate upsert on re-upload, and the host
    "delete this team's answer" action)."""
    delete_storage_file_on_commit(instance.file, "survey file answer")


# ---------------------------------------------------------------------------
# Deferred import, mirroring rescue/documents.py exactly (see that module's
# note below its model classes for the full ordering-hazard story): the
# views below import their forms locally instead of at module top level.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Host: list + create (creation is bound to the builder, no standalone
# "new survey" form -- mirrors RescueMapListView/RescueMapEditorView).
# ---------------------------------------------------------------------------


class RescueSurveyStaffMixin(TeamResourcesRequiredMixin):
    """Staff survey pages. Hosts manage every survey. Anyone else (the rescue committee)
    only manages surveys whose every target is a league they hold the capability in:
    an untargeted survey reaches every team of the tournament, so it stays host-only, as
    does one that targets another sport's teams."""

    def can_manage_survey(self, survey):
        if self.staff.everything:
            return True
        targets = list(
            League.objects.filter(
                models.Q(targeted_surveys=survey) | models.Q(teams__targeted_surveys=survey)
            ).distinct()
        )
        return bool(targets) and all(self.can_use_league(league) for league in targets)

    def manageable_survey(self, pk):
        survey = get_object_or_404(Survey, pk=pk, tournament=self.tournament)
        if not self.can_manage_survey(survey):
            raise PermissionDenied(
                "This survey is for hosts: it reaches teams outside the rescue leagues you manage."
            )
        return survey


class RescueSurveyListView(RescueSurveyStaffMixin, TemplateView):
    """Tournament-scoped (not league-scoped -- a survey targets leagues/
    teams via M2M) list of surveys, plus a name-only create form that
    mints a blank Survey and redirects straight into the builder. Callers
    who are not hosts only see the surveys they may manage."""

    template_name = "rescue/survey_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        from rescue.forms import RescueSurveyCreateForm

        surveys = [
            survey
            for survey in Survey.objects.filter(tournament=self.tournament).order_by("-opens_at")
            if self.can_manage_survey(survey)
        ]
        ctx.update(
            {
                "tournament": self.tournament,
                "surveys": surveys,
                "create_form": kwargs.get("create_form")
                or RescueSurveyCreateForm(tournament=self.tournament),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        from rescue.forms import RescueSurveyCreateForm

        form = RescueSurveyCreateForm(request.POST, tournament=self.tournament)
        # A new survey starts untargeted (every team), which only hosts may manage.
        # Anyone else starts it on the leagues they manage (their sport's).
        start_leagues = [
            league for league in self.tournament.leagues.all() if self.can_use_league(league)
        ]
        if not self.staff.everything and not start_leagues:
            form.add_error(None, "There is no league you manage to target a survey at yet.")
        if form.is_valid():
            survey = form.save()
            if not self.staff.everything:
                survey.leagues.set(start_leagues)
            return redirect("rescue:survey_edit", slug=self.tournament.slug, pk=survey.pk)
        ctx = self.get_context_data(create_form=form)
        return self.render_to_response(ctx, status=400)


# ---------------------------------------------------------------------------
# Host: builder (scalar settings + raw JSON questions textarea)
# ---------------------------------------------------------------------------


def _questions_builder_can_load(questions):
    """Whether the visual builder can seed from a flat survey question list (the survey
    counterpart of ``rescue.documents._builder_can_load``)."""
    return isinstance(questions, list) and all(isinstance(q, dict) for q in questions)


class RescueSurveyBuilderView(RescueSurveyStaffMixin, View):
    """Survey settings and questions. The questions use the hand-in form's visual builder
    (``templates/rescue/_block_builder.html`` + ``static/js/rescue_document_builder.js``) over
    the flat question list, with its raw-JSON editor as the fallback."""

    template_name = "rescue/survey_builder.html"

    def _survey(self):
        return self.manageable_survey(self.kwargs["pk"])

    def _form(self, survey, data=None):
        from rescue.forms import RescueSurveyBuilderForm

        # An untargeted survey reaches every team, which only hosts may set up.
        return RescueSurveyBuilderForm(
            data,
            instance=survey,
            tournament=self.tournament,
            require_targets=not self.staff.everything,
            allowed_leagues=None
            if self.staff.everything
            else [lg for lg in self.tournament.leagues.all() if self.can_use_league(lg)],
        )

    def get(self, request, *args, **kwargs):
        survey = self._survey()
        return render(request, self.template_name, self._context(survey, self._form(survey)))

    def post(self, request, *args, **kwargs):
        survey = self._survey()
        form = self._form(survey, request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Survey saved.")
            return redirect("rescue:survey_edit", slug=self.tournament.slug, pk=survey.pk)
        return render(request, self.template_name, self._context(survey, form), status=400)

    def _context(self, survey, form):
        # Seeds the shared visual builder (``rescue_document_builder.js`` in ``data-flat``
        # mode) like ``RescueDocumentConfigView._context``: from the submitted questions on
        # a failed save, or, when the builder cannot load them (or the raw editor wrote
        # them), the raw text reopens in the JSON editor.
        builder_questions = survey.questions
        raw_questions_json = None
        if form.is_bound:
            raw = form.data.get("questions_json") or ""
            try:
                submitted = json.loads(raw.strip() or "[]")
            except json.JSONDecodeError:
                submitted = None
            from_raw_editor = form.data.get("questions_editor") == "json"
            if not from_raw_editor and _questions_builder_can_load(submitted):
                builder_questions = submitted
            else:
                raw_questions_json = raw
        return {
            "tournament": self.tournament,
            "survey": survey,
            "form": form,
            "builder_blocks": builder_questions,
            "raw_blocks_json": raw_questions_json,
            "league_options": [
                {"id": league.pk, "label": league.abbrev}
                for league in self.tournament.leagues.order_by("abbrev")
            ],
        }


# ---------------------------------------------------------------------------
# Host: answers review (every targeted team, even unanswered ones)
# ---------------------------------------------------------------------------


class RescueSurveyAnswersView(RescueSurveyStaffMixin, TemplateView):
    """One row per team targeted by the survey (including teams that
    haven't answered yet, matching the source's "see who hasn't responded"
    purpose), one column per non-``explanationOnly`` question, plus a
    per-team delete action -- POST-field-discriminated on this same URL,
    mirroring CabinetFolderView's delete-vs-upload split."""

    template_name = "rescue/survey_answers.html"

    def _survey(self):
        return self.manageable_survey(self.kwargs["pk"])

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context(self._survey()))

    def post(self, request, *args, **kwargs):
        survey = self._survey()
        team_pk = request.POST.get("delete_team_pk")
        if team_pk:
            # Only current targets: a retargeted survey keeps answers of teams no longer shown.
            SurveyAnswer.objects.filter(
                survey=survey, team__in=survey.targeted_teams(), team_id=team_pk
            ).delete()
            messages.success(request, "Answer deleted.")
        return redirect("rescue:survey_answers", slug=self.tournament.slug, pk=survey.pk)

    def _context(self, survey):
        questions = [q for q in survey.questions if q.get("type") != "explanationOnly"]
        teams = list(survey.targeted_teams())
        answers_by_team = {
            a.team_id: a
            for a in SurveyAnswer.objects.filter(survey=survey, team__in=teams).prefetch_related(
                "files"
            )
        }
        rows = []
        for team in teams:
            answer = answers_by_team.get(team.pk)
            rows.append({"team": team, "answer": answer, "cells": self._cells(questions, answer)})
        return {
            "tournament": self.tournament,
            "survey": survey,
            "questions": questions,
            "rows": rows,
        }

    @staticmethod
    def _cells(questions, answer):
        cells = []
        for question in questions:
            qid = question["question_id"]
            cell = {"question": question, "value": None, "file": None}
            if answer is not None:
                if question["type"] == "file":
                    cell["file"] = next(
                        (f for f in answer.files.all() if f.question_id == qid), None
                    )
                elif question["type"] == "teamVote":
                    voted_pk = answer.answers.get(qid)
                    cell["value"] = Team.objects.filter(pk=voted_pk).first() if voted_pk else None
                elif question["type"] == "select":
                    raw = answer.answers.get(qid)
                    cell["value"] = next(
                        (
                            opt["label"]
                            for opt in question.get("options", [])
                            if opt.get("key") == raw
                        ),
                        raw,
                    )
                else:
                    cell["value"] = answer.answers.get(qid)
            cells.append(cell)
        return cells


class RescueSurveyFileServeView(RescueSurveyStaffMixin, View):
    """Stream one team's survey file answer to staff. Mirrors
    ``rescue.cabinet.CabinetServeView``: a direct MEDIA_URL link would
    bypass authorization, and production has no media route outside
    DEBUG. Scoped through the survey's tournament, so a file pk from
    another tournament (or another survey) 404s."""

    def get(self, request, *args, **kwargs):
        survey = self.manageable_survey(kwargs["pk"])
        file_answer = get_object_or_404(
            SurveyFileAnswer,
            pk=kwargs["file_pk"],
            answer__survey=survey,
            answer__team__in=survey.targeted_teams(),
        )
        try:
            return FileResponse(
                file_answer.file.open("rb"),
                filename=file_answer.original_name,
                as_attachment=True,
            )
        except FileNotFoundError as exc:
            raise Http404("Survey file is missing from storage.") from exc


# ---------------------------------------------------------------------------
# Team portal: survey answer form
# ---------------------------------------------------------------------------


def _teamvote_candidates(survey, question, team):
    """Teams offered by a ``teamVote`` question's ``<select>``: restricted
    to ``teamvote_leagues`` if set, else every team in the tournament --
    excluding the answering team itself either way. See module docstring
    for why "unset" means "every team", not "no teams"."""
    league_ids = question.get("teamvote_leagues")
    qs = Team.objects.filter(league__tournament_id=survey.tournament_id)
    if league_ids:
        qs = qs.filter(league_id__in=league_ids)
    return qs.exclude(pk=team.pk)


def _render_questions(survey, answer, team, errors=None, answers=None):
    """Flatten ``survey.questions`` + the team's current answers/files/
    errors into template-friendly dicts, mirroring
    ``rescue.documents._render_blocks`` (Django templates cannot index a
    dict by a variable key). ``answers`` overrides ``answer.answers`` (the
    rejected POST's answers, so a 400 re-render keeps what the team typed)."""
    errors = errors or {}
    if answers is None:
        answers = answer.answers
    files_by_qid = {f.question_id: f for f in answer.files.all()} if answer.pk else {}
    rendered = []
    for question in survey.questions:
        qid = question["question_id"]
        entry = {
            **question,
            "answer": answers.get(qid, ""),
            "file": files_by_qid.get(qid),
            "errors": errors.get(qid) or [],
        }
        if question["type"] == "teamVote":
            entry["candidates"] = _teamvote_candidates(survey, question, team)
            voted_pk = entry["answer"]
            entry["voted_team"] = Team.objects.filter(pk=voted_pk).first() if voted_pk else None
        rendered.append(entry)
    return rendered


def _validate_answers(survey, answer, team, request):
    """Validate a POSTed answer set against ``survey.questions`` server-
    side -- the source enforces none of this (a bare unauthenticated-shape
    PUT). Every non-``explanationOnly`` question is required (no per-
    question toggle exists in the source schema, see module docstring).
    Returns ``(answers, errors)``: ``answers`` is the new
    ``SurveyAnswer.answers`` dict, ``errors`` maps
    ``question_id -> [message, ...]``. When there are errors, ``answers``
    holds what was posted (including rejected text/scale/select values, but
    never an invalid team vote) for re-rendering; it must not be saved."""
    existing_file_qids = set(answer.files.values_list("question_id", flat=True))
    answers = dict(answer.answers)
    errors = {}

    for question in survey.questions:
        qid = question["question_id"]
        qtype = question["type"]

        if qtype == "explanationOnly":
            continue

        if qtype == "file":
            if qid not in existing_file_qids:
                errors[qid] = ["This file is required. Upload it before submitting."]
            continue

        raw = (request.POST.get(qid) or "").strip()
        if not raw:
            answers.pop(qid, None)
            errors[qid] = ["This field is required."]
            continue

        if qtype == "teamVote":
            # Only a valid candidate is kept: _render_questions looks the
            # voted team up by this value.
            if not _teamvote_candidates(survey, question, team).filter(pk=raw).exists():
                answers.pop(qid, None)
                errors[qid] = ["Select a valid team."]
                continue
            answers[qid] = raw
            continue

        # Keep the posted value even if a check below rejects it, so the
        # 400 re-render does not lose the team's text. "input" is plain
        # text/textarea (autoescaped on render) -- the source's rich-text
        # Quill editor is a deliberate simplification, matching
        # rescue.documents's same call for its "input" question type.
        answers[qid] = raw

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

    return answers, errors


class RescueSurveyFormView(TeamPortalMixin, View):
    """Team-facing survey answer form.

    GET renders the question list with current answers, read-only (no
    form controls) when not editable, or a clean "opens on <date>" state
    (no questions rendered at all) when ``now < survey.opens_at`` --
    fixing the source's own bug where only the API enforced ``open``, not
    the page render (see module docstring).

    POST is one of two shapes, discriminated by the presence of
    ``upload_question_id`` (each ``file`` question renders its own small,
    non-nested ``<form>`` posting just that field): a per-question file
    upload that never sets ``fixed``/``submitted_at`` (so teams can draft
    file answers before the real submit), or the main answer submission
    that validates every question and sets ``submitted_at``/``fixed`` on a
    qualifying submit.
    """

    template_name = "rescue/survey_portal.html"

    def _survey(self):
        survey = get_object_or_404(
            Survey, pk=self.kwargs["survey_pk"], tournament=self.tournament, enabled=True
        )
        if not survey.targets_team(self.team):
            raise Http404
        return survey

    def _answer(self, survey):
        if self.request.method != "POST" and self.tournament.is_archived:
            # Archived: no writes, so no row. An unsaved blank stands in (nothing submitted).
            existing = SurveyAnswer.objects.filter(survey=survey, team=self.team).first()
            return existing or SurveyAnswer(survey=survey, team=self.team)
        answer, _created = SurveyAnswer.objects.get_or_create(survey=survey, team=self.team)
        return answer

    def get(self, request, *args, **kwargs):
        survey = self._survey()
        answer = self._answer(survey)
        # Team-services staff bypass the opens_at/deadline/fixed gates (see
        # ``TeamPortalMixin.staff_can``).
        is_staff = self.staff_can(Cap.TEAM_RESOURCES)
        if not is_staff and not survey.is_open():
            return self._render_not_open(request, survey)
        editable = not self.tournament.is_archived and (
            is_staff or (survey.is_writable() and (survey.allow_reedit or not answer.fixed))
        )
        return self._render(request, survey, answer, editable=editable)

    def post(self, request, *args, **kwargs):
        survey = self._survey()
        answer = self._answer(survey)
        is_staff = self.staff_can(Cap.TEAM_RESOURCES)
        if not is_staff and not survey.is_open():
            return HttpResponseForbidden("This survey is not open yet.")

        upload_qid = request.POST.get("upload_question_id")
        if upload_qid:
            return self._handle_file_upload(request, survey, answer, upload_qid, is_staff)

        if not is_staff and (forbidden := self._write_forbidden(survey, answer)):
            return forbidden

        answers, errors = _validate_answers(survey, answer, self.team, request)
        if errors:
            return self._render(
                request, survey, answer, editable=True, errors=errors, answers=answers, status=400
            )

        answer.answers = answers
        answer.submitted_at = timezone.now()
        if not survey.allow_reedit:
            answer.fixed = True
        answer.save(update_fields=["answers", "submitted_at", "fixed"])

        if answer.fixed:
            message = "Saved \u2013 the survey is now locked."
        elif survey.deadline and survey.deadline > timezone.now():
            message = f"Saved \u2013 changes can be made until {format_deadline(self.tournament, survey.deadline)}."
        else:
            message = "Saved \u2013 changes can still be made."
        messages.success(request, message)
        return self._redirect(survey)

    def _handle_file_upload(self, request, survey, answer, qid, is_staff):
        from rescue.forms import SurveyFileUploadForm

        question = next(
            (q for q in survey.questions if q["question_id"] == qid and q["type"] == "file"), None
        )
        if question is None:
            raise Http404
        if not is_staff and (forbidden := self._write_forbidden(survey, answer)):
            return forbidden

        form = SurveyFileUploadForm(files=request.FILES)
        if not form.is_valid():
            errors = {qid: list(form.errors.get("file", ["Invalid file."]))}
            return self._render(request, survey, answer, editable=True, errors=errors, status=400)

        upload = form.cleaned_data["file"]
        with transaction.atomic():
            SurveyFileAnswer.objects.filter(answer=answer, question_id=qid).delete()
            SurveyFileAnswer.objects.create(
                answer=answer, question_id=qid, file=upload, original_name=upload.name
            )
        messages.success(request, "File uploaded.")
        return self._redirect(survey)

    @staticmethod
    def _write_forbidden(survey, answer):
        """The team-facing write gates shared by answer submit and file upload."""
        if not survey.is_writable():
            return HttpResponseForbidden("The submission deadline for this survey has passed.")
        if answer.fixed and not survey.allow_reedit:
            return HttpResponseForbidden("This survey does not allow more than one submission.")
        return None

    def _redirect(self, survey):
        return redirect(
            "rescue:team_survey",
            slug=self.tournament.slug,
            team_pk=self.team.pk,
            token=self.portal_token,
            survey_pk=survey.pk,
        )

    def _render_not_open(self, request, survey):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
                "portal_token": self.portal_token,
                "survey": survey,
                "not_yet_open": True,
            },
        )

    def _render(self, request, survey, answer, *, editable, errors=None, answers=None, status=200):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
                "portal_token": self.portal_token,
                "survey": survey,
                "answer": answer,
                "editable": editable,
                "not_yet_open": False,
                "questions": _render_questions(survey, answer, self.team, errors, answers),
            },
            status=status,
        )
