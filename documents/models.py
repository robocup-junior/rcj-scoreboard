"""Documents, reviews, Cabinet, team portal and surveys: the sport-neutral models.

Moved out of ``rescue`` with their tables kept (state-only, then renamed). Views and helpers
live in the sibling modules (``portal``, ``submit``, ``hub``, ``review``, ``cabinet``,
``surveys``)."""

import secrets
from uuid import uuid4

from auditlog.models import LogEntry
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from core.audit import audit_register, created_changes, log_bulk, not_yet_logged
from core.models import League, StaffGrant, Team
from core.roles import REVIEWER_ROLES
from core.storage import delete_storage_file_on_commit


def _generate_access_token():
    return secrets.token_urlsafe(32)


class TeamPortal(models.Model):
    """Shared self-service access for one team: a single bearer token gates
    every team-portal surface (document submission, survey answers, cabinet
    read view) -- mirrors the source CMS's ``Team.document.token``, which is
    *not* document-specific despite its name (migration plan Phase 4/5,
    "Cross-cutting decision: one shared team self-service token").

    Unlike the source, the token can be regenerated (invalidating any
    previously-shared link) -- the source token is permanent, a real gap.
    """

    team = models.OneToOneField("core.Team", on_delete=models.CASCADE, related_name="portal")
    access_token = models.CharField(
        max_length=43, unique=True, db_index=True, default=_generate_access_token
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.team} portal"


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
#: (``SubmissionFile``/``SubmissionImage`` here,
#: ``documents.models.SurveyFileAnswer``) -- longer ids would pass on SQLite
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


def validate_blocks_shape(blocks):
    """Validate the shape of a ``Document.blocks`` JSON tree.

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


def cabinet_file_path(instance, filename):
    """media/cabinet/<tournament_id>/league/<league_id>/<filename> or
    .../team/<team_id>/<filename> -- mirrors ``soccer.robot_photo_path``."""
    if instance.league_id:
        return f"cabinet/{instance.tournament_id}/league/{instance.league_id}/{filename}"
    if instance.team_id:
        return f"cabinet/{instance.tournament_id}/team/{instance.team_id}/{filename}"
    return f"cabinet/{instance.tournament_id}/{instance.sport or 'everyone'}/{filename}"


class CabinetFile(models.Model):
    """One uploaded file in a league's or a team's Cabinet folder.

    A league-scoped row is "bulk distribution" (every team in that league can read it via
    the team portal, and -- see ``TeamCabinetDownloadView`` -- so can any team elsewhere in
    the same tournament, a kept source quirk); a team-scoped row is "individual
    distribution" (only that team can read it). Two wider folders (P-M4): a **sport** folder
    (``sport`` set, no league or team: every team of that sport) and the **Everyone** folder
    (nothing set: every team of the tournament).
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="cabinet_files"
    )
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="cabinet_files",
    )
    team = models.ForeignKey(
        "core.Team",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="cabinet_files",
    )
    #: A league type (``League.Type`` value) for a sport folder; blank otherwise.
    sport = models.CharField(max_length=16, blank=True, default="")
    file = models.FileField(upload_to=cabinet_file_path)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100, blank=True, default="")
    size = models.PositiveBigIntegerField(default=0)
    # blank=True deviates from the migration plan's illustrative snippet
    # (which omits it) -- added to match soccer.RobotPhoto.uploaded_by,
    # the exact field this one is modeled on, so full_clean()/ModelForm
    # validation doesn't demand a value on legitimate uploaded_by=None
    # paths (Django admin, bulk/programmatic writes).
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(league__isnull=False, team__isnull=True, sport="")
                    | models.Q(league__isnull=True, team__isnull=False, sport="")
                    | models.Q(league__isnull=True, team__isnull=True)
                ),
                name="cabinetfile_one_folder",
            ),
        ]

    def __str__(self):
        return self.original_name

    def save(self, *args, **kwargs):
        # Django's save() skips validation; run the cross-field invariant
        # explicitly so it cannot persist via the programmatic path (fail
        # loudly), not only through forms/full_clean(). Mirrors
        # RobotPhoto.save()/Module.save().
        self.clean()
        super().save(*args, **kwargs)

    @property
    def folder(self) -> str:
        """``league``, ``team``, ``sport`` or ``everyone``."""
        if self.league_id:
            return "league"
        if self.team_id:
            return "team"
        return "sport" if self.sport else "everyone"

    def clean(self):
        if self.league_id and self.team_id:
            raise ValidationError("A file is in a league folder or a team folder, never both.")
        if self.sport and (self.league_id or self.team_id):
            raise ValidationError("A sport folder file has no league or team.")
        if self.sport and self.sport not in League.Type.values:
            raise ValidationError({"sport": "Unknown sport."})
        if (
            self.league_id
            and self.tournament_id
            and self.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"league": "League must belong to the same tournament as the file."}
            )
        if (
            self.team_id
            and self.tournament_id
            and self.team.league.tournament_id != self.tournament_id
        ):
            raise ValidationError({"team": "Team must belong to the same tournament as the file."})


@receiver(post_delete, sender=CabinetFile)
def _delete_cabinet_file(sender, instance, **kwargs):
    """Remove the storage object when a CabinetFile row is deleted.

    Rows are deleted through more paths than the UI (Django admin, FK
    cascades from League/Team/Tournament), hence a signal receiver.
    """
    delete_storage_file_on_commit(instance.file, "cabinet file")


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

    See ``UPLOAD_PATH_QUESTION_ID_CHARS``."""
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
        # Mirrors Document.save()/clean().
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
    mirroring ``SubmissionFile``."""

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


def rescue_document_file_path(instance, filename):
    """media/rescue-documents/<tournament_id>/team/<team_id>/<question_id prefix>/<filename>

    See ``UPLOAD_PATH_QUESTION_ID_CHARS`` for why only a prefix of the id is used."""
    team = instance.submission.portal.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return f"rescue-documents/{team.league.tournament_id}/team/{team.id}/{qdir}/{filename}"


class DocumentQuerySet(models.QuerySet):
    def on(self):
        """The documents that are on: everything but requirement Off."""
        return self.exclude(requirement=Document.Requirement.OFF)


class Document(models.Model):
    """One document a league's teams hand in (a poster, a safety form, Rescue's document
    submission): its own requirement, deadline, hand-in mode, rubric and ranking weight. A
    league has as many as its host sets up, none by default. ``blocks`` is the question tree;
    see ``validate_blocks_shape`` for its required shape.

    Every field defaults to what Rescue's document did (``late_policy=closed``,
    ``score_mode=normalized``, not counted toward a ranking)."""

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
        "core.Tournament", on_delete=models.CASCADE, related_name="documents"
    )
    #: Null for an item every team of the tournament (or of one sport) hands in (P-M3); then
    #: ``sport`` says who ("" = everyone). Only unscored items are ever given a null league.
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        related_name="documents",
        null=True,
        blank=True,
    )
    #: Who hands a league-less item in: blank for everyone, else a league type ("soccer").
    #: Unused (blank) on an item that has a league.
    sport = models.CharField(max_length=16, blank=True, default="")
    #: Percent of the league's document score this document gives when it counts toward the
    #: ranking; the counting documents of a league add up to 100 (``documents.scoring``).
    ranking_weight = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    #: What the host calls the item ("Poster", "Safety form"). Unique within a league.
    name = models.CharField(max_length=120, blank=True, default="")
    #: What the team reads on its form (sanitized rich text, ``core.richtext``).
    description = models.TextField(blank=True, default="")
    #: Cabinet files the description links to (rebuilt on every save of the item; P-M5).
    linked_files = models.ManyToManyField(
        "documents.CabinetFile", blank=True, related_name="linked_by_items"
    )
    #: The type the row was made from (``DocumentType``), or null for an empty document. Only
    #: "Reset to type" reads it; editing the type never touches the row.
    type = models.ForeignKey(
        "documents.DocumentType",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="documents",
    )
    #: Rows of one "created together" item share this key (P-M3); blank for a single row.
    shared_key = models.UUIDField(null=True, blank=True)
    #: off, optional or required; "off" takes the document out of every team's hand-ins.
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
    score_mode = models.CharField(
        max_length=10, choices=ScoreMode.choices, default=ScoreMode.NORMALIZED
    )
    #: Per-tournament scoring settings for ``absolute`` mode (maximum points, rubric level
    #: values, bonus points). Empty means the template's defaults.
    scoring = models.JSONField(default=dict, blank=True)
    order = models.PositiveIntegerField(default=0)
    max_length = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)

    objects = DocumentQuerySet.as_manager()

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["league", "name"], name="rescuedocumentconfig_name"),
        ]

    def __str__(self):
        who = self.league if self.league_id else self.scope_label
        return f"{who} {(self.name or 'document').lower()} config"

    def save(self, *args, **kwargs):
        # Skips validation on Django's raw save() path; run the invariants
        # explicitly so malformed blocks cannot persist programmatically
        # (management commands, fixtures, Django admin), not only through
        # DocumentForm. Mirrors CabinetFile.save()/clean().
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
    def is_on(self) -> bool:
        """Whether the document is on; the instance form of ``Document.objects.on()``."""
        return self.requirement != self.Requirement.OFF

    @property
    def is_unscored(self) -> bool:
        """An unscored submission (V4-16): collected and reviewed, but it gives no number and
        does not feed the ranking. Stored in ``scoring`` so Rescue's rows are untouched."""
        return bool((self.scoring or {}).get("unscored"))


class DocumentType(models.Model):
    """A reusable starting point for documents: the site library (``tournament`` null, edited by
    a superuser) and a tournament's own copies (edited by its hosts). A document made from a type
    copies its settings once; nothing is copied into a tournament by itself."""

    class Scope(models.TextChoices):
        LEAGUE = "league", "One league"
        EVERYONE = "everyone", "Everyone"

    tournament = models.ForeignKey(
        "core.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="document_types",
    )
    #: The site type a tournament copy was made from.
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    hand_in = models.CharField(
        max_length=8, choices=Document.HandIn.choices, default=Document.HandIn.FORM
    )
    formats = models.JSONField(default=list, blank=True)
    max_file_mb = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)
    requirement = models.CharField(
        max_length=10, choices=Document.Requirement.choices, default=Document.Requirement.OPTIONAL
    )
    counts_toward_ranking = models.BooleanField(default=False)
    unscored = models.BooleanField(default=False)
    scope = models.CharField(max_length=10, choices=Scope.choices, default=Scope.LEAGUE)
    #: The review builder's payload (``sync_review_blocks``); empty for no rubric.
    rubric = models.JSONField(default=list, blank=True)
    #: Maximum points, level values and bonus of ``absolute`` scoring.
    scoring = models.JSONField(default=dict, blank=True)
    score_mode = models.CharField(
        max_length=10, choices=Document.ScoreMode.choices, default=Document.ScoreMode.ABSOLUTE
    )
    late_policy = models.CharField(
        max_length=12, choices=Document.LatePolicy.choices, default=Document.LatePolicy.ACCEPT_LATE
    )
    late_penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    deadline_zone = models.CharField(max_length=64, blank=True, default="")
    #: A league type ("soccer") the type is for; blank for any.
    sport = models.CharField(max_length=16, blank=True, default="")
    year = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["tournament_id", "name", "id"]

    def __str__(self):
        return self.name

    def clean(self):
        errors = validate_blocks_shape(self.blocks)
        if errors:
            raise ValidationError({"blocks": errors})


def items_for_team(team, *, on=False):
    """The documents of ``team`` (P-M3): its league's rows, the rows of its sport and the rows
    for everyone (a row with no league). ``on`` keeps only documents that are on (not Off).
    This is the one resolver: the portal, the hand-in filter and
    ``missing_items`` read it."""
    from django.db.models import Q

    league = team.league
    qs = Document.objects.filter(
        Q(league_id=league.pk)
        | Q(
            league__isnull=True,
            tournament_id=league.tournament_id,
            sport__in=["", league.league_type],
        )
    )
    if on:
        qs = qs.on()
    return qs


class Submission(models.Model):
    """One team's hand-in of one document: one row per (team portal, document). ``enabled`` and
    ``deadline`` (falling back to the document's) gate whether the team can still edit.
    ``submitted_at``, ``late`` and ``penalty_percent`` are set when the team hands in after
    the deadline (late hand-ins are accepted and marked); review scoring reads the penalty."""

    portal = models.ForeignKey(
        "documents.TeamPortal", on_delete=models.CASCADE, related_name="submissions"
    )
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="submissions")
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
                fields=["portal", "document"], name="rescueteamdocument_one_per_config"
            ),
        ]

    def __str__(self):
        return f"{self.portal.team} document"

    @property
    def team(self):
        return self.portal.team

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
        return config.late_policy == Document.LatePolicy.ACCEPT_LATE

    def is_late(self, config, *, at=None):
        """Whether a save at ``at`` (default now) is past this team's deadline."""
        deadline = self.deadline or config.default_deadline
        return bool(deadline) and deadline < (at or timezone.now())

    def record_version(self, *, saved_by=None, late=False, at=None):
        """Keep the current answers and file list as a new ``SubmissionVersion`` (C-MAT-1).
        Call it after a save with content; the files stay in storage while a version refers
        to them (see ``_delete_rescue_document_file``)."""
        files = [
            {"question_id": f.question_id, "name": f.file.name, "original_name": f.original_name}
            for f in self.files.all()
        ]
        return SubmissionVersion.objects.create(
            submission=self,
            saved_at=at or self.submitted_at or timezone.now(),
            saved_by=saved_by,
            late=late,
            answers=dict(self.answers),
            files=files,
        )

    def on_time_version(self):
        """The last version saved before the deadline (None when there is none)."""
        return self.versions.filter(late=False).order_by("-saved_at", "-pk").first()


class SubmissionVersion(models.Model):
    """One kept save of a team hand-in (C-MAT-1): the answers and the file list as saved, with
    when, by whom (``saved_by`` is None when the team saved through its portal link) and
    whether it was after the deadline. ``files`` is ``[{"question_id", "name",
    "original_name"}]``, ``name`` being the storage name. The newest row equals the live
    document; the on-time version is the newest one that is not ``late``."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="versions")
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
        return f"{self.submission} version {self.saved_at:%Y-%m-%d %H:%M}"

    def file_for(self, question_id):
        return next((f for f in self.files if f["question_id"] == question_id), None)


def _version_file_names(submission_id):
    names = set()
    for files in SubmissionVersion.objects.filter(submission_id=submission_id).values_list(
        "files", flat=True
    ):
        names.update(f["name"] for f in files)
    return names


class SubmissionFile(models.Model):
    """One uploaded file answering a file-type question (picture/movie/pdf/
    zip). Re-uploading the same question replaces (delete+recreate) rather
    than accumulating -- an improvement over the source's ``trash/``
    never-delete behaviour."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="files")
    question_id = models.CharField(max_length=64)
    file = models.FileField(upload_to=rescue_document_file_path)
    original_name = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "question_id"], name="rescuedocumentfile_one_per_question"
            ),
        ]

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=SubmissionFile)
def _delete_rescue_document_file(sender, instance, **kwargs):
    """Remove the storage object when a SubmissionFile row is deleted
    (including the delete+recreate upsert on re-upload below). A file any kept version
    refers to stays; ``_delete_version_files`` removes it with the last version."""
    if instance.file.name in _version_file_names(instance.submission_id):
        return
    delete_storage_file_on_commit(instance.file, "rescue document file")


@receiver(post_delete, sender=SubmissionVersion)
def _delete_version_files(sender, instance, **kwargs):
    """A version is gone (its document was deleted): remove the files nothing else refers to."""
    still_used = _version_file_names(instance.submission_id) | set(
        SubmissionFile.objects.filter(submission_id=instance.submission_id).values_list(
            "file", flat=True
        )
    )
    for entry in instance.files:
        if entry["name"] not in still_used:
            delete_storage_file_on_commit(
                SubmissionFile(file=entry["name"]).file, "rescue document version file"
            )


def rescue_document_answer_image_path(instance, filename):
    """media/rescue-documents/<tournament_id>/team/<team_id>/<question_id prefix>/inline/<hex>-<filename>

    Only a short random prefix: the image is served through its
    ``access_key`` capability URL, never by storage name, and the full
    path has to fit FileField's 100-char ``max_length``."""
    team = instance.submission.portal.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return (
        f"rescue-documents/{team.league.tournament_id}/team/{team.id}/"
        f"{qdir}/inline/{uuid4().hex[:12]}-{filename}"
    )


def _generate_answer_image_key():
    return secrets.token_urlsafe(32)


class SubmissionImage(models.Model):
    """One inline image embedded in an ``input``-type question's rich-text
    answer via the Quill editor's image button/drag-drop/paste (``static/
    js/rich_text_editor.js`` -- mirrors the source CMS's ``document/
    form.js`` ``imageUpload`` handler posting to ``/api/document/files/
    usercontent/:teamId/:token``, see ``AnswerImageUploadView``
    below for this port's equivalent).

    Unlike ``SubmissionFile`` there is no one-per-question constraint:
    an ``input`` answer's rich text can embed any number of images, and
    re-editing the answer does not delete previously-embedded rows --
    an image removed from the text becomes an orphaned row with nothing
    referencing it. This is a deliberate non-goal, not an oversight: the
    source never garbage-collects unused uploads either (``trash/``-style
    accumulation is the documented source behaviour for every upload
    surface in this app, see ``SubmissionFile``'s docstring)."""

    submission = models.ForeignKey(
        Submission, on_delete=models.CASCADE, related_name="answer_images"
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


@receiver(post_delete, sender=SubmissionImage)
def _delete_rescue_document_answer_image(sender, instance, **kwargs):
    delete_storage_file_on_commit(instance.file, "rescue document answer image")


class Reviewer(models.Model):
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

    user = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="reviewer_grants")
    league = models.ForeignKey("core.League", on_delete=models.CASCADE, related_name="reviewers")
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
    """Keep a ``Reviewer`` row in every league of the sport for each reviewer grant.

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
        Reviewer.objects.bulk_create(
            [
                Reviewer(user_id=user_id, league_id=league_id, via_grant=True)
                for user_id in granted_users
                for league_id in league_ids
            ],
            ignore_conflicts=True,
        )
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing writer logged.
        log_bulk(
            not_yet_logged(
                Reviewer.objects.filter(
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
            Reviewer.objects.filter(
                user_id=revoked.user_id, league_id__in=league_ids, via_grant=True
            ).delete()


class Review(models.Model):
    """One reviewer's scoring of one team's document submission -- upserted
    on save, one row per (document, reviewer) (source: the CMS's ``review``
    collection has a unique ``{team, competition, reviewer}`` index,
    ``models/document.js:13``; ``document`` already identifies the team via
    ``Submission.portal.team`` so a separate competition FK would
    be redundant here).

    ``scores`` mirrors ``Submission.answers``' per-question-id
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
    ``Submission.penalty_percent`` -- reserved for this purpose
    since it was added (see that field's docstring); ``compute_document_
    score`` reads it directly instead of duplicating it here.
    """

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="reviews")
    scores = models.JSONField(default=dict)
    submitted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "reviewer"], name="rescuedocumentreview_one_per_reviewer"
            ),
        ]

    def __str__(self):
        return f"{self.reviewer} review of {self.submission}"


class ReviewBlock(models.Model):
    """A scorable rubric section within one league's review configuration.

    ``client_key`` is a UUID minted once by the browser-side builder
    (``static/js/review_builder.js``) and never regenerated -- it
    is the stable identity ``sync_review_blocks`` diffs the posted tree
    against on every save (this feature reuses the "single big POST, JS
    builder" UX from ``document_builder.js``, but persists into
    real relational rows rather than a JSONField, since block/question
    identity here is referenced by ``ReviewAssignment`` and joined
    against for scoring -- the migration plan's JSON-vs-column rule:
    "promote to real columns when ... permission-checked ... or
    aggregated"). A real Django PK would not exist yet for a block the
    user just added client-side, so it cannot be the identity the client
    round-trips."""

    league = models.ForeignKey(
        "core.League", on_delete=models.CASCADE, related_name="review_blocks"
    )
    #: The material this rubric section belongs to (Rescue: the league's ``document`` config).
    #: ``league`` stays for the existing lookups; ``clean()`` keeps the two in step.
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="review_blocks")
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    weight = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=1,
        help_text="0 excludes this block from scoring entirely.",
    )
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "client_key"], name="rescuereviewblock_one_per_key"
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.league})"

    def clean(self):
        super().clean()
        if self.document_id and self.league_id and self.document.league_id != self.league_id:
            raise ValidationError({"document": "The material must belong to the block's league."})


class ReviewQuestion(models.Model):
    """One scale rubric question (default 1-6, host-configurable bounds)
    within a :class:`ReviewBlock`. ``description`` is the rubric
    text a reviewer reads before voting -- host-authored, sanitized like
    Mail compose bodies (``core.richtext.sanitize_host_html``), NOT the
    team-authored ``sanitize_answer_html`` used for submission answers
    (different trust level, see that module's docstring)."""

    review_block = models.ForeignKey(
        ReviewBlock, on_delete=models.CASCADE, related_name="questions"
    )
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True, default="")
    scale_least = models.IntegerField(default=1)
    scale_most = models.IntegerField(default=6)
    required = models.BooleanField(default=True)
    #: Rubric levels for the soccer 0/1/3/5 picker: ``[{"label": ..., "points": ...}]``.
    #: ``None`` keeps the integer scale (Rescue).
    levels = models.JSONField(null=True, blank=True)
    #: A bonus item (extra points on top of the rubric, for example open-sourcing files).
    bonus = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "client_key"], name="rescuereviewquestion_one_per_key"
            ),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if (
            self.scale_least is not None
            and self.scale_most is not None
            and self.scale_least >= self.scale_most
        ):
            raise ValidationError({"scale_most": "scale_most must be greater than scale_least."})


class ReviewAssignment(models.Model):
    """Grants one already-granted :class:`~Reviewer`
    the right to score one :class:`ReviewBlock` -- optionally
    narrowed to a single ``team`` (a judging panel covering only certain
    teams); ``team=None`` means "every team in the league" (the common
    case). Several reviewers may share a block and one reviewer may
    cover several blocks -- M2M through this table, not a 1:1 grant.

    Two partial-unique constraints (mirroring ``soccer.Referee``'s
    ``referee_one_account_per_tournament`` pattern) rather than one plain
    ``UniqueConstraint`` on all three fields: a plain constraint would
    let ``team=NULL`` rows collide invisibly on every database that
    treats NULL as distinct (SQLite, PostgreSQL), silently allowing
    duplicate "all teams" grants for the same (block, reviewer)."""

    review_block = models.ForeignKey(
        ReviewBlock, on_delete=models.CASCADE, related_name="assignments"
    )
    reviewer = models.ForeignKey(
        Reviewer, on_delete=models.CASCADE, related_name="block_assignments"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    #: A host named this reviewer for a team they have a conflict of interest with, and
    #: confirmed it (the confirmation is in the activity log).
    conflict_confirmed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "reviewer", "team"],
                condition=models.Q(team__isnull=False),
                name="rescuereviewassignment_one_per_reviewer_block_team",
            ),
            models.UniqueConstraint(
                fields=["review_block", "reviewer"],
                condition=models.Q(team__isnull=True),
                name="rescuereviewassignment_one_per_reviewer_block_all_teams",
            ),
        ]

    def __str__(self):
        scope = f" ({self.team})" if self.team_id else " (all teams)"
        return f"{self.reviewer} on block {self.review_block_id}{scope}"

    def clean(self):
        super().clean()
        if (
            self.team_id
            and self.review_block_id
            and self.team.league_id != self.review_block.league_id
        ):
            raise ValidationError({"team": "Team must belong to the review block's league."})
        if (
            self.reviewer_id
            and self.review_block_id
            and self.reviewer.league_id != self.review_block.league_id
        ):
            raise ValidationError(
                {"reviewer": "Reviewer must be granted for the same league as this block."}
            )


audit_register(
    TeamPortal,
    tournament="team__league__tournament",
    exclude_fields=["access_token"],  # a bearer secret: log that a link exists, not its value
)

for _model, _path in (
    # Team documents and their review (#402): the answers are logged in full (the old text
    # must stay available); the Activity page shows long values collapsed.
    (Document, "tournament"),
    (Submission, "portal__team__league__tournament"),
    (SubmissionFile, "submission__portal__team__league__tournament"),
    (Reviewer, "league__tournament"),
    (Review, "submission__portal__team__league__tournament"),
    (ReviewBlock, "league__tournament"),
    (ReviewQuestion, "review_block__league__tournament"),
    (ReviewAssignment, "review_block__league__tournament"),
):
    audit_register(_model, tournament=_path)


@receiver(post_save, sender=Document)
def _create_handin_mail_texts(sender, instance, created, raw=False, **kwargs):
    """A tournament's first document brings its hand-in link and reminder texts into Mail ->
    Templates, so no page has to write them on a plain GET."""
    if created and not raw:
        from core.mail_texts import ensure_mail_texts

        ensure_mail_texts(instance.tournament)
