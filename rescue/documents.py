"""Document submission: team-facing form + host config builder.

Source CMS surface: ``/api/document``, ``/document``, ``/admin/:id/documents``
(host builder), plus team-facing pages reachable from ``mypage``. Migration
plan Phase 4/5, section "C. Document submission".

``DocumentReviewer`` (the reviewer-account grant) and
``DocumentReview`` (one reviewer's submitted scores) are also
defined here -- the *account* half of review setup, independent of
where the rubric/scoring structure lives. Everything about the rubric
itself (blocks, questions, block-level assignment, scoring, the
reviewer-facing queue/form) lives in ``rescue.review`` instead -- see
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
import json
import re
import secrets
from uuid import uuid4

from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, URLValidator
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.views.generic import TemplateView, View

from core.archive import lock_tournament, locks_tournament
from core.audit import created_changes, log_bulk, not_yet_logged
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League, StaffGrant, Team
from core.richtext import sanitize_answer_html
from core.roles import REVIEWER_ROLES, Cap, Sport
from core.storage import delete_storage_file_on_commit
from core.widgets import league_label
from rescue.portal import TeamPortalMixin, get_or_create_team_profile, team_portal_url

#: The 7 question types that apply to the team-facing form. ``run`` (an 8th
#: source type) is review-only and deliberately not accepted here -- config
#: JSON declaring a ``run`` question is rejected by ``validate_blocks_shape``
#: just like any other unknown type.
DOCUMENT_QUESTION_TYPES = frozenset(
    {
        "explanationOnly",
        "input",
        "select",
        "choice",
        "scale",
        "picture",
        "movie",
        "pdf",
        "zip",
        "file",
        "url",
    }
)
#: ``file`` takes the formats and size the material's config allows (soccer materials);
#: the others keep their fixed per-type rules (Rescue).
DOCUMENT_FILE_QUESTION_TYPES = frozenset({"picture", "movie", "pdf", "zip", "file"})

#: Below this many reviewers who scored a given question, compute_document_scores
#: falls back to a plain average; at or above it, the single highest and single
#: lowest raw score are dropped before averaging (an "Olympic trim") -- source:
#: ``routes/api/ranking.js:18,791-797`` (``MINIMUM_REVIEWER = 5``).
MINIMUM_REVIEWER = 5

#: ``question_id`` is stored in ``CharField(max_length=64)`` columns
#: (``DocumentFile``/``DocumentAnswerImage`` here,
#: ``rescue.surveys.SurveyFileAnswer``) -- longer ids would pass on SQLite
#: and fail with a DataError on PostgreSQL, so the shape validators reject
#: them up front.
QUESTION_ID_MAX_LENGTH = 64

#: How much of ``question_id`` goes into an upload's storage directory.
#: FileField's default ``max_length`` is 100, and a 64-char id plus the
#: tournament/team prefix would leave no room for the filename (Django's
#: storage raises SuspiciousFileOperation once the directory alone is too
#: long). The storage name is never parsed back -- rows carry the full
#: ``question_id`` -- so a prefix is enough to keep uploads grouped, and
#: the storage backend truncates/uniquifies the filename to fit.
UPLOAD_PATH_QUESTION_ID_CHARS = 32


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


def _choice_shape_errors(qprefix, question):
    """The shape errors of a ``choice`` question: a pick-one or pick-several question over a list
    of options ``{key, label}`` (an imported team option also has ``team_id``). The list may be
    empty while the host has not imported or typed the options yet."""
    errors = []
    options = question.get("options", [])
    if not isinstance(options, list):
        return [f"{qprefix}: 'options' must be an array."]
    seen = set()
    for k, option in enumerate(options):
        if not isinstance(option, dict) or not option.get("key") or not option.get("label"):
            errors.append(f"{qprefix}, option {k + 1}: requires non-empty 'key' and 'label'.")
            continue
        if option["key"] in seen:
            errors.append(f"{qprefix}, option {k + 1}: duplicate key '{option['key']}'.")
        seen.add(option["key"])
        team_id = option.get("team_id")
        if team_id is not None and (isinstance(team_id, bool) or not isinstance(team_id, int)):
            errors.append(f"{qprefix}, option {k + 1}: 'team_id' must be a whole number.")
    if "import" in question and not isinstance(question["import"], dict):
        errors.append(f"{qprefix}: 'import' must be an object.")
    max_choices = question.get("max_choices", 1)
    if isinstance(max_choices, bool) or not isinstance(max_choices, int) or max_choices < 1:
        errors.append(f"{qprefix}: 'max_choices' must be a whole number of at least 1.")
    return errors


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


def validate_blocks_shape(blocks):
    """Validate the shape of a ``DocumentConfig.blocks`` JSON tree.

    Returns a list of human-readable error strings (empty = valid). Does
    not mutate ``blocks``. Every block needs a unique string ``block_id`` +
    ``title`` + a ``questions`` array; every question needs a unique string
    ``question_id`` + a ``type`` in ``DOCUMENT_QUESTION_TYPES`` + ``title``,
    plus type-specific shape (``scale`` needs ``scale.least < scale.most``,
    ``select`` needs a non-empty ``options`` array of ``{key, label}``).

    Block/question ids are minted by whoever authors the JSON (a UUID hex
    is a good default, e.g. ``uuid.uuid4().hex`` -- there is no rich
    client-side builder here to mint them automatically, see this module's
    docstring). Any non-empty string id of at most
    ``QUESTION_ID_MAX_LENGTH`` characters works; nothing here enforces UUID
    format specifically.

    An optional ``weight`` key on a block (int or float, default 1 when
    absent) feeds ``compute_document_scores``'s per-block weighting -- a
    block with ``weight: 0`` is excluded from scoring entirely (source:
    ``routes/api/ranking.js:720``, ``if (block.weight == 0) continue;``).
    """
    errors = []
    if not isinstance(blocks, list):
        return ["blocks must be a JSON array."]

    seen_block_ids = set()
    seen_question_ids = set()
    for i, block in enumerate(blocks):
        prefix = f"Block {i + 1}"
        if not isinstance(block, dict):
            errors.append(f"{prefix}: must be a JSON object.")
            continue

        block_id = block.get("block_id")
        if not block_id or not isinstance(block_id, str):
            errors.append(f"{prefix}: missing or invalid 'block_id' (must be a non-empty string).")
        elif block_id in seen_block_ids:
            errors.append(f"{prefix}: duplicate block_id '{block_id}'.")
        else:
            seen_block_ids.add(block_id)

        if not block.get("title") or not isinstance(block.get("title"), str):
            errors.append(f"{prefix}: missing or invalid 'title'.")

        weight = block.get("weight")
        if weight is not None and (
            isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0
        ):
            errors.append(f"{prefix}: 'weight' must be a non-negative number if set.")

        questions = block.get("questions")
        if not isinstance(questions, list):
            errors.append(f"{prefix}: 'questions' must be a JSON array.")
            questions = []

        for j, question in enumerate(questions):
            qprefix = f"{prefix}, question {j + 1}"
            if not isinstance(question, dict):
                errors.append(f"{qprefix}: must be a JSON object.")
                continue

            question_id = question.get("question_id")
            if not question_id or not isinstance(question_id, str):
                errors.append(
                    f"{qprefix}: missing or invalid 'question_id' (must be a non-empty string)."
                )
            elif len(question_id) > QUESTION_ID_MAX_LENGTH:
                errors.append(
                    f"{qprefix}: 'question_id' must be at most {QUESTION_ID_MAX_LENGTH} characters."
                )
            elif question_id in seen_question_ids:
                errors.append(f"{qprefix}: duplicate question_id '{question_id}'.")
            else:
                seen_question_ids.add(question_id)

            qtype = question.get("type")
            if qtype not in DOCUMENT_QUESTION_TYPES:
                errors.append(
                    f"{qprefix}: invalid 'type' {qtype!r} "
                    f"(must be one of {sorted(DOCUMENT_QUESTION_TYPES)})."
                )

            if not question.get("title") or not isinstance(question.get("title"), str):
                errors.append(f"{qprefix}: missing or invalid 'title'.")

            if qtype == "scale":
                scale = question.get("scale")
                if (
                    not isinstance(scale, dict)
                    or not isinstance(scale.get("least"), int)
                    or not isinstance(scale.get("most"), int)
                    or scale.get("least") >= scale.get("most")
                ):
                    errors.append(
                        f"{qprefix}: 'scale' questions require "
                        "{'least': int, 'most': int} with least < most."
                    )

            if qtype == "select":
                options = question.get("options")
                if not isinstance(options, list) or not options:
                    errors.append(
                        f"{qprefix}: 'select' questions require a non-empty 'options' array."
                    )
                else:
                    for k, option in enumerate(options):
                        if (
                            not isinstance(option, dict)
                            or not option.get("key")
                            or not option.get("label")
                        ):
                            errors.append(
                                f"{qprefix}, option {k + 1}: requires non-empty 'key' and 'label'."
                            )

            if qtype == "choice":
                errors += _choice_shape_errors(qprefix, question)

            max_length = question.get("max_length")
            if max_length is not None and (not isinstance(max_length, int) or max_length <= 0):
                errors.append(f"{qprefix}: 'max_length' must be a positive integer if set.")

    return errors


def rescue_document_file_path(instance, filename):
    """media/rescue-documents/<tournament_id>/team/<team_id>/<question_id prefix>/<filename>

    See ``UPLOAD_PATH_QUESTION_ID_CHARS`` for why only a prefix of the id is used."""
    team = instance.document.profile.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return f"rescue-documents/{team.league.tournament_id}/team/{team.id}/{qdir}/{filename}"


class DocumentConfig(models.Model):
    """One row per (league, material kind). Rescue has exactly one, ``kind="document"``
    (confirmed flat in source, no stage concept); soccer leagues get one per material
    (TDP, poster, video, engineering journal, #402). ``blocks`` is the question tree; see
    ``validate_blocks_shape`` for its required shape.

    The class and table names keep their ``Rescue`` prefix on purpose: renaming the tables
    would change every Rescue import, migration state and content-type for no behavioural
    gain (open question on #402). Soccer data sits under the same names, labelled
    "materials" in the UI.

    Every new field defaults to what Rescue already does (``late_policy=closed``,
    ``score_mode=normalized``, not counted toward a ranking), so an existing row keeps its
    behaviour after the migration; the soccer catalogue creates its rows with explicit
    values."""

    class Kind(models.TextChoices):
        #: Rescue's one document per league. Every other row is a hand-in item (P-M1): its
        #: identity is its ``name``, its origin the ``template_key``.
        DOCUMENT = "document", "Document (Rescue)"
        ITEM = "item", "Hand-in item"

    class Requirement(models.TextChoices):
        REQUIRED = "required", "Required"
        OPTIONAL = "optional", "Optional"
        OFF = "off", "Off"

    class HandIn(models.TextChoices):
        FILE = "file", "File upload"
        LINK = "link", "Link"
        FORM = "form", "Online form"

    class LatePolicy(models.TextChoices):
        CLOSED = "closed", "Closed at the deadline"
        ACCEPT_LATE = "accept_late", "Accept late, marked late"

    class ScoreMode(models.TextChoices):
        NORMALIZED = "normalized", "Normalized against the league's best"
        ABSOLUTE = "absolute", "Absolute points"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="rescue_document_configs"
    )
    #: Null for an item every team of the tournament (or of one sport) hands in (P-M3); then
    #: ``sport`` says who ("" = everyone). Only unscored items are ever given a null league.
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        related_name="document_configs",
        null=True,
        blank=True,
    )
    #: Who hands a league-less item in: blank for everyone, else a league type ("soccer").
    #: Unused (blank) on an item that has a league.
    sport = models.CharField(max_length=16, blank=True, default="")
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.DOCUMENT)
    #: What the host calls the item ("Poster", "Safety form"). Unique within a league.
    name = models.CharField(max_length=120, blank=True, default="")
    #: What the team reads on its form (sanitized rich text, ``core.richtext``).
    description = models.TextField(blank=True, default="")
    #: Cabinet files the description links to (rebuilt on every save of the item; P-M5).
    linked_files = models.ManyToManyField(
        "rescue.CabinetFile", blank=True, related_name="linked_by_items"
    )
    #: The template the row was filled from (``soccer.materials.CATALOGUE`` key), or blank for
    #: an item made from scratch. A template only fills the row once; it has no later effect.
    template_key = models.CharField(max_length=32, blank=True, default="")
    #: Rows of one "created together" item share this key (P-M3); blank for a single row.
    shared_key = models.UUIDField(null=True, blank=True)
    enabled = models.BooleanField(default=False)
    #: Rescue gates on ``enabled``; the soccer materials read ``requirement`` (off, optional,
    #: required). Both are kept so Rescue is unchanged.
    requirement = models.CharField(
        max_length=10, choices=Requirement.choices, default=Requirement.OPTIONAL
    )
    hand_in = models.CharField(max_length=8, choices=HandIn.choices, default=HandIn.FORM)
    file_formats = models.JSONField(default=list, blank=True)
    max_file_mb = models.PositiveIntegerField(null=True, blank=True)
    default_deadline = models.DateTimeField(null=True, blank=True)
    #: The zone the host read and typed ``default_deadline`` in: ``"aoe"`` (Anywhere on Earth,
    #: UTC-12), an IANA name such as ``"Europe/Berlin"``, or blank for the tournament's zone.
    #: Only changes how the deadline is shown and typed (P-M13').
    deadline_zone = models.CharField(max_length=64, blank=True, default="")
    late_policy = models.CharField(
        max_length=12, choices=LatePolicy.choices, default=LatePolicy.CLOSED
    )
    late_penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    counts_toward_ranking = models.BooleanField(default=False)
    ranking_points = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    score_mode = models.CharField(
        max_length=10, choices=ScoreMode.choices, default=ScoreMode.NORMALIZED
    )
    #: Per-tournament scoring settings for ``absolute`` mode (maximum points, rubric level
    #: values, bonus points). Empty means the catalogue defaults for ``kind``.
    scoring = models.JSONField(default=dict, blank=True)
    order = models.PositiveIntegerField(default=0)
    max_length = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "kind"],
                condition=models.Q(kind="document"),
                name="rescuedocumentconfig_one_document",
            ),
            models.UniqueConstraint(fields=["league", "name"], name="rescuedocumentconfig_name"),
        ]

    DOCUMENT_NAME = "Document Submission"

    def __str__(self):
        who = self.league if self.league_id else self.scope_label
        return f"{who} {(self.name or 'document').lower()} config"

    def save(self, *args, **kwargs):
        # Skips validation on Django's raw save() path; run the invariants
        # explicitly so malformed blocks cannot persist programmatically
        # (management commands, fixtures, Django admin), not only through
        # RescueDocumentConfigForm. Mirrors CabinetFile.save()/clean().
        if not self.name and self.kind == self.Kind.DOCUMENT:
            self.name = self.DOCUMENT_NAME
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        if (
            self.league_id
            and self.tournament_id
            and self.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"league": "League must belong to the same tournament as the config."}
            )
        errors = validate_blocks_shape(self.blocks)
        if errors:
            raise ValidationError({"blocks": errors})

    @property
    def scope_label(self) -> str:
        """Who hands the item in: its league, ``All soccer teams`` or ``Everyone``."""
        if self.league_id:
            return self.league.abbrev
        return f"All {self.sport} teams" if self.sport else "Everyone"

    @property
    def is_unscored(self) -> bool:
        """An unscored submission (V4-16): collected and reviewed, but it gives no number and
        does not feed the ranking. Stored in ``scoring`` so Rescue's rows are untouched."""
        return bool((self.scoring or {}).get("unscored"))


class MaterialsSeeded(models.Model):
    """Marks a soccer league whose standard hand-in items were created as rows (P-M1), so an
    item the host deleted is not created again on the next visit."""

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="materials_seeded"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.league} seeded"


def document_config_for(league, kind=DocumentConfig.Kind.DOCUMENT):
    """The league's config of ``kind``, or None. Replaces ``league.rescue_document_config``."""
    return DocumentConfig.objects.filter(league=league, kind=kind).first()


def get_or_create_document_config(league, tournament=None, kind=DocumentConfig.Kind.DOCUMENT):
    """The league's config of ``kind``, created disabled with the Rescue-compatible defaults."""
    config, _created = DocumentConfig.objects.get_or_create(
        league=league, kind=kind, defaults={"tournament": tournament or league.tournament}
    )
    return config


def items_for_team(team, *, on=False):
    """The hand-in items of ``team`` (P-M3): its league's rows, the rows of its sport and the
    rows for everyone (a row with no league). ``on`` keeps only items that are on (enabled and
    not Off). Rescue's one ``document`` row is not an item and never comes back. This is the one
    resolver: the portal, the to-do, the hand-in filter and ``missing_items`` read it."""
    from django.db.models import Q

    league = team.league
    qs = DocumentConfig.objects.filter(
        Q(league_id=league.pk)
        | Q(
            league__isnull=True,
            tournament_id=league.tournament_id,
            sport__in=["", league.league_type],
        )
    ).exclude(kind=DocumentConfig.Kind.DOCUMENT)
    if on:
        qs = qs.filter(enabled=True).exclude(requirement=DocumentConfig.Requirement.OFF)
    return qs


class TeamDocument(models.Model):
    """Per-team, per-material submission state: one row per (team profile, config). Rescue
    teams have one (the ``document`` config); soccer teams one per material.
    ``enabled``/``deadline`` gate team-portal editability;
    ``public``/``penalty_percent`` are consumed by the (deferred) reviewer
    scoring sub-slice, not read anywhere in this module. ``submitted_at`` and ``late``
    are set by the soccer hand-in rule (late hand-ins accepted and marked, #402)."""

    profile = models.ForeignKey(
        "rescue.RescueTeamProfile", on_delete=models.CASCADE, related_name="documents"
    )
    config = models.ForeignKey(
        DocumentConfig, on_delete=models.CASCADE, related_name="team_documents"
    )
    enabled = models.BooleanField(default=True)
    public = models.BooleanField(default=False)
    deadline = models.DateTimeField(null=True, blank=True)
    penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    answers = models.JSONField(default=dict)
    submitted_at = models.DateTimeField(null=True, blank=True)
    late = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "config"], name="rescueteamdocument_one_per_config"
            ),
        ]

    def __str__(self):
        return f"{self.profile.team} document"

    @property
    def team(self):
        return self.profile.team

    def is_editable(self, config, *, at=None):
        if not self.enabled:
            return False
        deadline = self.deadline or config.default_deadline
        if not deadline:
            return True
        if deadline >= (at or timezone.now()):
            return True
        # Past the deadline: soccer materials accept the hand-in and mark it late; Rescue
        # (and a host's hard close) refuses.
        return config.late_policy == DocumentConfig.LatePolicy.ACCEPT_LATE

    def is_late(self, config, *, at=None):
        """Whether a save at ``at`` (default now) is past this team's deadline."""
        deadline = self.deadline or config.default_deadline
        return bool(deadline) and deadline < (at or timezone.now())

    def record_version(self, *, saved_by=None, late=False, at=None):
        """Keep the current answers and file list as a new ``TeamDocumentVersion`` (C-MAT-1).
        Call it after a save with content; the files stay in storage while a version refers
        to them (see ``_delete_rescue_document_file``)."""
        files = [
            {"question_id": f.question_id, "name": f.file.name, "original_name": f.original_name}
            for f in self.files.all()
        ]
        return TeamDocumentVersion.objects.create(
            document=self,
            saved_at=at or self.submitted_at or timezone.now(),
            saved_by=saved_by,
            late=late,
            answers=dict(self.answers),
            files=files,
        )

    def on_time_version(self):
        """The last version saved before the deadline (None when there is none)."""
        return self.versions.filter(late=False).order_by("-saved_at", "-pk").first()


class TeamDocumentVersion(models.Model):
    """One kept save of a team hand-in (C-MAT-1): the answers and the file list as saved, with
    when, by whom (``saved_by`` is None when the team saved through its portal link) and
    whether it was after the deadline. ``files`` is ``[{"question_id", "name",
    "original_name"}]``, ``name`` being the storage name. The newest row equals the live
    document; the on-time version is the newest one that is not ``late``."""

    document = models.ForeignKey(TeamDocument, on_delete=models.CASCADE, related_name="versions")
    saved_at = models.DateTimeField()
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    late = models.BooleanField(default=False)
    answers = models.JSONField(default=dict)
    files = models.JSONField(default=list)

    class Meta:
        ordering = ["-saved_at", "-pk"]

    def __str__(self):
        return f"{self.document} version {self.saved_at:%Y-%m-%d %H:%M}"

    def file_for(self, question_id):
        return next((f for f in self.files if f["question_id"] == question_id), None)


def _version_file_names(document_id):
    names = set()
    for files in TeamDocumentVersion.objects.filter(document_id=document_id).values_list(
        "files", flat=True
    ):
        names.update(f["name"] for f in files)
    return names


class DocumentFile(models.Model):
    """One uploaded file answering a file-type question (picture/movie/pdf/
    zip). Re-uploading the same question replaces (delete+recreate) rather
    than accumulating -- an improvement over the source's ``trash/``
    never-delete behaviour."""

    document = models.ForeignKey(TeamDocument, on_delete=models.CASCADE, related_name="files")
    question_id = models.CharField(max_length=64)
    file = models.FileField(upload_to=rescue_document_file_path)
    original_name = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["document", "question_id"], name="rescuedocumentfile_one_per_question"
            ),
        ]

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=DocumentFile)
def _delete_rescue_document_file(sender, instance, **kwargs):
    """Remove the storage object when a DocumentFile row is deleted
    (including the delete+recreate upsert on re-upload below). A file any kept version
    refers to stays; ``_delete_version_files`` removes it with the last version."""
    if instance.file.name in _version_file_names(instance.document_id):
        return
    delete_storage_file_on_commit(instance.file, "rescue document file")


@receiver(post_delete, sender=TeamDocumentVersion)
def _delete_version_files(sender, instance, **kwargs):
    """A version is gone (its document was deleted): remove the files nothing else refers to."""
    still_used = _version_file_names(instance.document_id) | set(
        DocumentFile.objects.filter(document_id=instance.document_id).values_list("file", flat=True)
    )
    for entry in instance.files:
        if entry["name"] not in still_used:
            delete_storage_file_on_commit(
                DocumentFile(file=entry["name"]).file, "rescue document version file"
            )


def rescue_document_answer_image_path(instance, filename):
    """media/rescue-documents/<tournament_id>/team/<team_id>/<question_id prefix>/inline/<hex>-<filename>

    Only a short random prefix: the image is served through its
    ``access_key`` capability URL, never by storage name, and the full
    path has to fit FileField's 100-char ``max_length``."""
    team = instance.document.profile.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return (
        f"rescue-documents/{team.league.tournament_id}/team/{team.id}/"
        f"{qdir}/inline/{uuid4().hex[:12]}-{filename}"
    )


def _generate_answer_image_key():
    return secrets.token_urlsafe(32)


class DocumentAnswerImage(models.Model):
    """One inline image embedded in an ``input``-type question's rich-text
    answer via the Quill editor's image button/drag-drop/paste (``static/
    js/rich_text_editor.js`` -- mirrors the source CMS's ``document/
    form.js`` ``imageUpload`` handler posting to ``/api/document/files/
    usercontent/:teamId/:token``, see ``RescueDocumentAnswerImageUploadView``
    below for this port's equivalent).

    Unlike ``DocumentFile`` there is no one-per-question constraint:
    an ``input`` answer's rich text can embed any number of images, and
    re-editing the answer does not delete previously-embedded rows --
    an image removed from the text becomes an orphaned row with nothing
    referencing it. This is a deliberate non-goal, not an oversight: the
    source never garbage-collects unused uploads either (``trash/``-style
    accumulation is the documented source behaviour for every upload
    surface in this app, see ``DocumentFile``'s docstring)."""

    document = models.ForeignKey(
        TeamDocument, on_delete=models.CASCADE, related_name="answer_images"
    )
    question_id = models.CharField(max_length=64)
    file = models.ImageField(upload_to=rescue_document_answer_image_path)
    #: Capability key for the image-serving URL embedded in the answer HTML.
    #: Unguessable so the stored HTML never needs the team portal token.
    access_key = models.CharField(
        max_length=43, unique=True, default=_generate_answer_image_key, editable=False
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.file.name


@receiver(post_delete, sender=DocumentAnswerImage)
def _delete_rescue_document_answer_image(sender, instance, **kwargs):
    delete_storage_file_on_commit(instance.file, "rescue document answer image")


class DocumentReviewer(models.Model):
    """Grants ``user`` review rights over one league's document submissions.

    Source: a user's ``competitions[].role`` array containing ``"INTERVIEW"``
    (``routes/api/document.js`` gates on ``auth.authCompetitionRole(req.user,
    ..., "INTERVIEW")``; ``routes/api/ranking.js:710-712`` reads the same
    role to decide who counts as an "authorized" reviewer for
    ``getDocumentScore``). Review assignments hang off this per-league row.
    A ``core.StaffGrant`` reviewer role (all of rescue) is mirrored into these rows
    by :func:`sync_reviewer_rows`, the only place that creates them. Rows with
    ``via_grant=False`` were added per league before that and stay until revoked
    under Users & roles."""

    user = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="rescue_document_reviewer_grants"
    )
    league = models.ForeignKey(
        "core.League", on_delete=models.CASCADE, related_name="rescue_document_reviewers"
    )
    granted_at = models.DateTimeField(auto_now_add=True)
    #: True for rows mirrored from a ``StaffGrant`` reviewer role by
    #: :func:`sync_reviewer_rows`; False for older rows added per league by hand.
    via_grant = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "league"], name="rescuedocumentreviewer_one_per_league"
            ),
        ]

    def __str__(self):
        return f"{self.user} reviews {self.league}"


def sync_reviewer_rows(tournament, *, revoked=None) -> None:
    """Keep a ``DocumentReviewer`` row in every league of the sport for each reviewer grant.

    Each sport has its own reviewer role (``REVIEWER_ROLES``: ``rescue.reviewer``,
    ``soccer.reviewer``) and a grant covers every league of that sport. Called after a
    reviewer grant is added, after a league is created, and (with ``revoked``, already
    deleted) after a grant is removed. Rows created here carry ``via_grant=True``; on
    revoke only those rows of the revoked role's sport (and their review assignments) are
    deleted, unless another grant of the same role remains. Older rows added by hand
    (``via_grant=False``) are never touched.
    """
    grants = list(
        StaffGrant.objects.filter(
            tournament=tournament, role__in=list(REVIEWER_ROLES.values())
        ).values_list("user_id", "role")
    )
    if not grants and revoked is None:
        return
    for sport, role_key in REVIEWER_ROLES.items():
        granted_users = {user_id for user_id, role in grants if role == role_key}
        league_ids = set(
            League.objects.filter(tournament=tournament, league_type=sport).values_list(
                "pk", flat=True
            )
        )
        DocumentReviewer.objects.bulk_create(
            [
                DocumentReviewer(user_id=user_id, league_id=league_id, via_grant=True)
                for user_id in granted_users
                for league_id in league_ids
            ],
            ignore_conflicts=True,
        )
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing writer logged.
        log_bulk(
            not_yet_logged(
                DocumentReviewer.objects.filter(
                    user_id__in=granted_users, league_id__in=league_ids, via_grant=True
                )
            ),
            action=LogEntry.Action.CREATE,
            changes_for=created_changes,
        )
        if (
            revoked is not None
            and revoked.role == role_key
            and revoked.user_id not in granted_users
        ):
            DocumentReviewer.objects.filter(
                user_id=revoked.user_id, league_id__in=league_ids, via_grant=True
            ).delete()


class DocumentReview(models.Model):
    """One reviewer's scoring of one team's document submission -- upserted
    on save, one row per (document, reviewer) (source: the CMS's ``review``
    collection has a unique ``{team, competition, reviewer}`` index,
    ``models/document.js:13``; ``document`` already identifies the team via
    ``TeamDocument.profile.team`` so a separate competition FK would
    be redundant here).

    ``scores`` mirrors ``TeamDocument.answers``' per-question-id
    shape, but every value is the reviewer's raw numeric rating for a
    ``scale``-type question (source only ever scores ``type == "scale"``
    questions -- ``routes/api/ranking.js:727``; non-scale question ids are
    simply never read by ``compute_document_scores``). ``submitted_at`` is
    scoreboard-only: the source review row is always "live" the instant
    it's saved, with no draft/final distinction -- adding one here lets a
    reviewer save partial progress without it counting toward
    ``compute_document_scores`` yet (see that function's
    ``submitted_at__isnull=False`` filter).

    Unlike the source, this model has **no per-review penalty field**: the
    CMS's penalty concept is a single percentage stored on the *team's*
    document (``team.document.penalty``, ``models/competition.js:350``,
    admin-editable via ``PUT /api/team/:id`` -- ``routes/api/
    competitions.js:353-354``), applied once per team inside
    ``getDocumentScore`` (``routes/api/ranking.js:740,798``), never
    per-reviewer. Scoreboard already has this exact field --
    ``TeamDocument.penalty_percent`` -- reserved for this purpose
    since it was added (see that field's docstring); ``compute_document_
    score`` reads it directly instead of duplicating it here.
    """

    document = models.ForeignKey(TeamDocument, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="rescue_document_reviews"
    )
    scores = models.JSONField(default=dict)
    submitted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["document", "reviewer"], name="rescuedocumentreview_one_per_reviewer"
            ),
        ]

    def __str__(self):
        return f"{self.reviewer} review of {self.document}"


# ---------------------------------------------------------------------------
# Deferred import, mirroring rescue/cabinet.py -- but in the OPPOSITE
# direction. Cabinet's CabinetFileUploadForm never references CabinetFile,
# so forms.py -> cabinet.py has no edge at all and cabinet.py can safely
# import its form at the bottom of the module. Here RescueDocumentConfigForm
# and RescueTeamDocumentForm are real ModelForms bound to the classes above,
# so rescue/forms.py legitimately needs `from rescue.documents import
# DocumentConfig, TeamDocument, validate_blocks_shape` at ITS
# top level -- and that import is what actually triggers this module being
# loaded in the first place (via rescue.models -> rescue.cabinet -> its
# bottom `from rescue.forms import CabinetFileUploadForm` -> rescue.forms's
# top-level imports). A bottom-of-module import here (`from rescue.forms
# import ...`, cabinet-style) would therefore reenter rescue.forms while
# it's still mid-import and crash on the not-yet-defined form classes. The
# views below import their forms locally (inside get()/post()) instead --
# by the time any request is dispatched, both modules are fully loaded, so
# this is just a normal, cheap (cached) import with no ordering hazard.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Host: tournament-wide document admin hub
# ---------------------------------------------------------------------------


class RescueDocumentAdminHubView(CapabilityRequiredMixin, TemplateView):
    """Tournament-wide document-admin hub -- the CMS's ``/admin/:id/
    documents`` equivalent (source: ``rcj-rescue-cms-1/views/document/
    admin.pug``): one screen listing every Rescue league with its
    document-submission status (config/enabled, teams with a saved
    answer, reviewers assigned, teams with a submitted review) and a
    direct link into each league's Config / Team access / Reviewers /
    Review queue sub-screens.

    Reachable from the Rescue landing page's Common row. Document config
    itself is genuinely per-league (``DocumentConfig`` is a League
    ``OneToOne``, unlike Survey/Reservation which are tournament-wide via
    M2M targeting) -- so unlike those two, there is no single tournament-
    wide config to land on, and without this hub the only way to reach
    any of the per-league document screens was drilling into that
    league's own page first. This hub is the fix: the CMS-equivalent
    single entry point, not a replacement for the per-league pages
    (``RescueDocumentConfigView`` and friends below still own the actual
    functionality; this view is read-only, pure aggregation)."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.RESCUE

    template_name = "rescue/document_admin.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(
            self.tournament.leagues.filter(league_type=League.Type.RESCUE).order_by("order", "name")
        )
        configs_by_league = {
            c.league_id: c
            for c in DocumentConfig.objects.filter(
                league__in=leagues, kind=DocumentConfig.Kind.DOCUMENT
            )
        }
        rows = []
        for league in leagues:
            reviewed_count = (
                DocumentReview.objects.filter(
                    document__profile__team__league=league, submitted_at__isnull=False
                )
                .values("document")
                .distinct()
                .count()
            )
            rows.append(
                {
                    "league": league,
                    "config": configs_by_league.get(league.id),
                    "team_count": league.teams.count(),
                    "submitted_count": TeamDocument.objects.filter(
                        profile__team__league=league,
                        config__kind=DocumentConfig.Kind.DOCUMENT,
                    )
                    .exclude(answers={})
                    .count(),
                    "reviewer_count": DocumentReviewer.objects.filter(league=league).count(),
                    "reviewed_count": reviewed_count,
                }
            )
        ctx.update({"tournament": self.tournament, "rows": rows})
        return ctx


def _builder_can_load(blocks):
    """Whether ``rescue_document_builder.js`` can seed from ``blocks``.

    ``rescue_review_builder.js`` reads blocks the same way, so the review
    config page (``rescue.review``) uses this guard too.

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


class RescueDocumentConfigView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """League-scoped host builder for DocumentConfig. See this
    module's docstring's "Host config builder note" for the visual
    block/question builder's scope."""

    required_caps = Cap.DOCS_CONFIGURE

    template_name = "rescue/document_config.html"

    def _get_or_create_config(self):
        league = _require_rescue_league(self.league)
        config = get_or_create_document_config(league, self.tournament)
        return league, config

    def _existing_config(self):
        """The saved config, or unsaved defaults when there is none (an archived first read)."""
        league = _require_rescue_league(self.league)
        config = document_config_for(league) or (
            DocumentConfig(league=league, tournament=self.tournament)
        )
        return league, config

    def _form_class(self):
        from rescue.forms import RescueDocumentConfigForm

        return getattr(self, "form_class", None) or RescueDocumentConfigForm

    def _redirect(self, league):
        return redirect("rescue:document_config", slug=self.tournament.slug, abbrev=league.abbrev)

    def get(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            # An archived tournament takes no writes, so the first visit must not create the
            # row: show the saved config, or the defaults when there is none, read-only.
            league, config = self._existing_config()
        else:
            league, config = self._get_or_create_config()
        form = self._form_class()(instance=config, tournament=self.tournament)
        return render(request, self.template_name, self._context(league, config, form))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        league, config = self._get_or_create_config()
        form = self._form_class()(request.POST, instance=config, tournament=self.tournament)
        if form.is_valid():
            form.save()
            messages.success(request, "Document config saved.")
            return self._redirect(league)
        return render(request, self.template_name, self._context(league, config, form), status=400)

    def _context(self, league, config, form):
        # Seed the builder from the submitted blocks on an invalid POST so a
        # failed save does not discard the host's unsaved edits. JSON the
        # builder cannot load falls back to the saved blocks: the builder
        # would start empty, and saving that empty builder writes `[]`.
        # The submitted text then reopens in the raw JSON editor so the host
        # can fix it instead of retyping it. A save made from the raw editor
        # (``blocks_editor=json``, set by the builder's submit handler) also
        # reopens there even when the builder could load it: the builder
        # keeps only the keys it models, so loading would silently drop
        # any extra keys the host typed on the next save.
        builder_blocks = config.blocks
        raw_blocks_json = None
        if not form.is_bound and not _builder_can_load(config.blocks):
            # Saved blocks the builder cannot read open in the raw editor, not as a blank
            # builder whose next save would write ``[]`` (V4-23).
            raw_blocks_json = json.dumps(config.blocks, indent=2)
        if form.is_bound:
            raw = form.data.get("blocks_json") or ""
            try:
                # Parse like ``clean_blocks_json``: blank means no blocks.
                submitted = json.loads(raw.strip() or "[]")
            except json.JSONDecodeError:
                submitted = None
            from_raw_editor = form.data.get("blocks_editor") == "json"
            if not from_raw_editor and _builder_can_load(submitted):
                builder_blocks = submitted
            else:
                raw_blocks_json = raw
        return {
            "tournament": self.tournament,
            "league": league,
            "config": config,
            "form": form,
            "builder_blocks": builder_blocks,
            "read_only": self.tournament.is_archived,
            "raw_blocks_json": raw_blocks_json,
            "hub_url": reverse("rescue:document_admin", kwargs={"slug": self.tournament.slug}),
            "teams_url": reverse(
                "rescue:document_config_teams", kwargs={"slug": self.tournament.slug}
            )
            + (f"?league={league.abbrev}" if league is not None else ""),
        }


# ---------------------------------------------------------------------------
# Host: per-team document access/state
# ---------------------------------------------------------------------------


class RescueTeamDocumentListView(CapabilityRequiredMixin, TemplateView):
    """Every team across every Rescue league in the tournament with its
    document-submission state (enabled/public/deadline/penalty), each row
    a single-row-edit form (mirrors ``RescueRunEditView``'s edit-then-
    redirect-back shape, but without a dedicated per-team URL: the row to
    update is discriminated by a ``team_pk`` POST field on this same list
    URL, mirroring ``CabinetFolderView``'s delete-vs-upload
    discrimination), plus a copy-able portal link per team.

    Promoted from a per-league screen to one tournament-wide table
    (feature request: "team access [should be] a general config that
    shows a screen with all teams at once, including all leagues").
    Filterable by league and searchable by team name entirely
    client-side (``static/js/rescue_team_access_filter.js``, live on
    every keystroke/select change, no server round-trip -- feature
    request: "I dont want to click the filter button every time"): the
    view always renders every team, and ``?league=<abbrev>``/``?q=...``
    only seed the filter controls' *initial* value (for a deep link,
    e.g. from the per-league Document config page, and as the no-JS
    fallback -- with JS disabled the ``<form method="get">`` still
    round-trips and the empty-state text still reads correctly, since
    every team is always in the response regardless; only the pre-
    filled control values differ from a bare visit)."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.RESCUE

    template_name = "rescue/document_teams.html"

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        team = get_object_or_404(
            Team,
            pk=request.POST.get("team_pk"),
            league__tournament=self.tournament,
            league__league_type=League.Type.RESCUE,
        )
        # Lazily create the profile the first time a host touches this
        # team's document access -- do not require pre-created profiles.
        profile = get_or_create_team_profile(team)
        config = get_or_create_document_config(team.league, self.tournament)
        document, _created = TeamDocument.objects.get_or_create(profile=profile, config=config)
        form = self._row_form(team, document, data=request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated document access for {team.name}.")
            return redirect(self._list_url())
        # Every row has the same fields, so name the team in the summary
        # links. Relabel the cached bound fields: is_valid() already built them.
        for bound_field in form:
            bound_field.label = f"{team.name} \u00b7 {bound_field.label}"
        return render(
            request,
            self.template_name,
            self._context(error_team_pk=team.pk, error_form=form),
            status=400,
        )

    def _list_url(self):
        url = reverse("rescue:document_config_teams", kwargs={"slug": self.tournament.slug})
        query = self.request.GET.urlencode()
        return f"{url}?{query}" if query else url

    def _row_form(self, team, document, data=None):
        from rescue.forms import RescueTeamDocumentForm

        # One form per row on a single page: per-row ids keep them unique
        # and let the "Not saved" summary link to the failing row's input.
        form = RescueTeamDocumentForm(
            data, instance=document, tournament=self.tournament, auto_id=f"id_team{team.pk}_%s"
        )
        # HTML5 form="..." attribute lets each row's inputs live inside the
        # <table> while submitting to a same-named empty <form> placed
        # outside it -- valid markup for "one form per table row" without
        # nesting <form> inside <tr>. See document_teams.html.
        form_id = f"doc-row-{team.pk}"
        for field in form.fields.values():
            field.widget.attrs["form"] = form_id
        return form

    def _context(self, error_team_pk=None, error_form=None):
        leagues = list(
            self.tournament.leagues.filter(league_type=League.Type.RESCUE).order_by("order", "name")
        )
        selected_leagues = [x.strip() for x in self.request.GET.getlist("league") if x.strip()]
        # One league keeps the single-value key the no-JS fallback always had.
        selected_league = selected_leagues[0] if len(selected_leagues) == 1 else ""
        q = (self.request.GET.get("q") or "").strip()

        teams = (
            Team.objects.filter(league__in=leagues)
            .select_related("league", "rescue_profile")
            .order_by("league__order", "league__name", "name")
        )

        documents_by_team = {
            d.profile.team_id: d
            for d in TeamDocument.objects.filter(
                profile__team__league__in=leagues, config__kind=DocumentConfig.Kind.DOCUMENT
            ).select_related("profile")
        }
        # Archived: link only existing portals; minting a profile here would write.
        archived = self.tournament.is_archived
        rows = []
        for team in teams:
            document = documents_by_team.get(team.pk)
            if error_team_pk == team.pk:
                form = error_form
            else:
                form = self._row_form(team, document or TeamDocument(profile_id=None))
            rows.append(
                {
                    "team": team,
                    "league": team.league,
                    "document": document,
                    "form": form,
                    "portal_url": (
                        None
                        if archived and not hasattr(team, "rescue_profile")
                        else team_portal_url(self.request, team)
                    ),
                }
            )
        return {
            "tournament": self.tournament,
            "error_form": error_form,
            "leagues": leagues,
            "selected_league": selected_league,
            "selected_leagues": selected_leagues,
            "league_pick": [(lg.abbrev, league_label(lg)) for lg in leagues],
            "q": q,
            "rows": rows,
        }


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
                team = document.profile.team if document.profile_id else None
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

    def kept_file(qid, entry):
        if entry is None:
            return None
        return {
            "pk": live[qid].pk if qid in live else None,
            "original_name": entry["original_name"],
        }

    blocks = []
    shown_answers, shown_files = set(), set()
    for block in config.blocks:
        questions = []
        for question in block.get("questions", []):
            qid = question["question_id"]
            entry = version.file_for(qid)
            rendered = {
                **question,
                "answer": version.answers.get(qid, ""),
                "file": kept_file(qid, entry),
                "errors": [],
            }
            if question.get("type") == "choice":
                rendered["picked_labels"] = choice_labels(question, rendered["answer"])
            elif (
                question.get("type") == "select"
                and rendered["answer"]
                and not any(
                    option.get("key") == rendered["answer"]
                    for option in question.get("options", ())
                )
            ):
                # The saved option label is unknown; retain its actual key safely.
                rendered["type"], rendered["title"] = "saved", qid
                rendered["answer"] = json.dumps(rendered["answer"], ensure_ascii=False)
            if question.get("type") in DOCUMENT_FILE_QUESTION_TYPES:
                shown_files.add(qid)
            elif question.get("type") != "explanationOnly":
                shown_answers.add(qid)
            questions.append(rendered)
        blocks.append({**block, "questions": questions})
    # Versions predate form snapshots: retain the stored IDs and values, without
    # presenting a current or invented label as the removed question's old wording.
    remaining = [
        {
            "question_id": qid,
            "title": qid,
            "type": "saved",
            "answer": json.dumps(version.answers[qid], ensure_ascii=False, indent=2),
        }
        for qid in sorted(set(version.answers) - shown_answers)
    ]
    remaining += [
        {
            "question_id": entry["question_id"],
            "title": entry["question_id"],
            "type": "file",
            "file": kept_file(entry["question_id"], entry),
        }
        for entry in version.files
        if entry["question_id"] not in shown_files
    ]
    if remaining:
        blocks.append({"title": "Saved content outside the current form", "questions": remaining})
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
        from rescue.deadlines import deadline_text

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
    errors)``: ``answers`` is the new ``TeamDocument.answers`` dict,
    ``file_uploads`` maps ``question_id -> validated UploadedFile`` ready to
    upsert, ``errors`` maps ``question_id -> [message, ...]``. When there are
    errors, ``answers`` holds what was posted (sanitized, including the
    rejected values) for re-rendering the form; it must not be saved."""
    from rescue.forms import RescueDocumentFileUploadForm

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
                team = document.profile.team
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
    """Whether the kept ``DocumentFile`` holds exactly the upload ``digest`` describes: the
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
        return self.kwargs.get("item", DocumentConfig.Kind.DOCUMENT)

    def _config(self):
        if self.item == DocumentConfig.Kind.DOCUMENT:
            config = get_object_or_404(
                DocumentConfig,
                league=self.team.league,
                enabled=True,
                kind=DocumentConfig.Kind.DOCUMENT,
            )
        else:
            # Anything of the team's own league (as before), and the wider items for its sport
            # or for everyone (P-M3).
            config = get_object_or_404(
                DocumentConfig.objects.filter(
                    models.Q(league=self.team.league)
                    | models.Q(pk__in=items_for_team(self.team, on=True).values("pk")),
                    enabled=True,
                ),
                pk=self.item if str(self.item).isdigit() else 0,
            )
        if config.requirement == DocumentConfig.Requirement.OFF:
            raise Http404
        return config

    def _done_url(self):
        if self.item == DocumentConfig.Kind.DOCUMENT:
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
        if self.item == DocumentConfig.Kind.DOCUMENT:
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
        # Lazily create the TeamDocument row itself (not just the
        # RescueTeamProfile, already guaranteed by TeamPortalMixin) the
        # first time this team's portal document page is visited.
        if self.request.method != "POST" and self.tournament.is_archived:
            # Archived: no writes, so no row. An unsaved default stands in (nothing submitted).
            existing = TeamDocument.objects.filter(profile=self.profile, config=config).first()
            return existing or TeamDocument(profile=self.profile, config=config)
        document, _created = TeamDocument.objects.get_or_create(profile=self.profile, config=config)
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
            document = TeamDocument.objects.select_for_update().get(pk=document.pk)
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
            if (
                document.submitted_at or document.answers or document.files.exists()
            ) and not document.versions.exists():
                # Migrated Rescue content can lack a submission timestamp. Preserve it
                # before replacement, using this save time when its original time is unknown.
                document.record_version(late=document.late, at=document.submitted_at or now)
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
                DocumentFile.objects.filter(document=document, question_id=qid).delete()
                upload.seek(0)
                DocumentFile.objects.create(
                    document=document, question_id=qid, file=upload, original_name=upload.name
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
        from rescue.forms import RescueDocumentAnswerImageUploadForm

        item = self.kwargs.get("item", DocumentConfig.Kind.DOCUMENT)
        if item == DocumentConfig.Kind.DOCUMENT:
            config = DocumentConfig.objects.filter(
                league=self.team.league, enabled=True, kind=DocumentConfig.Kind.DOCUMENT
            ).first()
        else:
            config = (
                DocumentConfig.objects.filter(
                    models.Q(league=self.team.league)
                    | models.Q(pk__in=items_for_team(self.team, on=True).values("pk")),
                    enabled=True,
                )
                .filter(pk=item if str(item).isdigit() else 0)
                .first()
            )
        if config is None:
            return JsonResponse({"error": "Document submission is not enabled."}, status=404)
        document, _created = TeamDocument.objects.get_or_create(profile=self.profile, config=config)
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

        image = DocumentAnswerImage.objects.create(
            document=document, question_id=question_id, file=form.cleaned_data["file"]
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
            DocumentAnswerImage,
            access_key=kwargs["key"],
            document__profile__team__league__tournament=self.tournament,
        )
        try:
            return FileResponse(image.file.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Answer image is missing from storage.") from exc
