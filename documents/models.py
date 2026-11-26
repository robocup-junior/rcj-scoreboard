"""Documents, reviews, and Cabinet: the sport-neutral models.

A document belongs to one league; a team hands it in (``Submission``, one per team and
document) and reviewers score it (``Review``). Views and helpers live in the sibling modules."""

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

from core.activity.audit import audit_register, created_changes, log_bulk, not_yet_logged
from core.models import League
from core.people.service import held_permissions
from core.roles import REVIEWER_ROLES, ROLES
from core.storage import delete_storage_file_on_commit

#: The question types of the team-facing form; a ``run`` question is review-only and rejected by
#: ``validate_blocks_shape`` like any other unknown type.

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
#: ``file`` takes the formats and size the document allows (soccer documents);
#: the others keep their fixed per-type rules.
DOCUMENT_FILE_QUESTION_TYPES = frozenset({"picture", "movie", "pdf", "zip", "file"})

#: Below this many reviewers who scored a given question, compute_document_scores
#: falls back to a plain average; at or above it, the single highest and single
#: lowest raw score are dropped before averaging (an "Olympic trim").
MINIMUM_REVIEWER = 5

#: ``question_id`` is stored in ``CharField(max_length=64)`` columns
#: (``SubmissionFile``/``SubmissionImage``) -- longer ids would pass on SQLite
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

    Block/question ids are minted by whoever authors the JSON; any non-empty string of at most
    ``QUESTION_ID_MAX_LENGTH`` characters works.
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

    A league row is read by every team of that league and a team row by that team only. A
    **sport** row (``sport`` set, no league or team) is read by every team of that sport and an
    **Everyone** row (nothing set) by every team of the tournament.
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
                name="documents_cabinetfile_one_folder",
            ),
        ]

    def __str__(self):
        return self.original_name

    def save(self, *args, **kwargs):
        # Django's save() skips validation; run the cross-field invariant
        # explicitly so it cannot persist via the programmatic path (fail
        # loudly), not only through forms/full_clean(). Mirrors
        # Photo.save()/Module.save().
        self.clean()
        super().save(*args, **kwargs)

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

    @classmethod
    def from_upload(cls, upload, user, **folder):
        """Store ``upload`` (an uploaded file) as ``user``'s, in the ``folder`` given as
        ``tournament`` and one of ``league``, ``team`` or ``sport``."""
        return cls.objects.create(
            file=upload,
            original_name=upload.name,
            content_type=upload.content_type or "",
            size=upload.size,
            uploaded_by=user,
            **folder,
        )


@receiver(post_delete, sender=CabinetFile)
def _delete_cabinet_file(sender, instance, **kwargs):
    """Remove the storage object when a CabinetFile row is deleted.

    Rows are deleted through more paths than the UI (Django admin, FK
    cascades from League/Team/Tournament), hence a signal receiver.
    """
    delete_storage_file_on_commit(instance.file, "cabinet file")


def submission_file_path(instance, filename):
    """media/documents/<tournament_id>/team/<team_id>/<question_id prefix>/<filename>

    See ``UPLOAD_PATH_QUESTION_ID_CHARS`` for why only a prefix of the id is used."""
    team = instance.submission.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return f"documents/{team.league.tournament_id}/team/{team.id}/{qdir}/{filename}"


class DocumentQuerySet(models.QuerySet):
    def on(self):
        """The documents that are on: everything but requirement Off."""
        return self.exclude(requirement=Document.Requirement.OFF)


class Document(models.Model):
    """One document a league's teams hand in (a poster, a safety form, a document
    submission): its own requirement, deadline, hand-in mode, rubric and ranking weight. A
    league has as many as its host sets up, none by default. ``blocks`` is the question tree;
    see ``validate_blocks_shape`` for its required shape.

    A new document starts like a new template: it accepts late hand-ins (marked late) and does
    not count toward a ranking. It gives its rubric points; how they count is set on the
    sport's Ranking page."""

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

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="documents"
    )
    #: The league whose teams hand the document in: a document has exactly one.
    league = models.ForeignKey("core.League", on_delete=models.CASCADE, related_name="documents")
    #: Percent of the league's document score this document gives when it counts toward the
    #: ranking; the counting documents of a league add up to 100 (``documents.scoring``).
    ranking_weight = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    #: What the host calls the item ("Poster", "Safety form"). Unique within a league.
    name = models.CharField(max_length=120, blank=True, default="")
    #: What the team reads on its form (sanitized rich text, ``core.richtext``).
    description = models.TextField(blank=True, default="")
    #: Cabinet files the description links to (rebuilt on every save of the item).
    linked_files = models.ManyToManyField(
        "documents.CabinetFile", blank=True, related_name="linked_by_items"
    )
    #: The type the row was made from (``DocumentType``), or null for an empty document. Only
    #: "Update from template" reads it; editing the type never touches the row.
    type = models.ForeignKey(
        "documents.DocumentType",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="documents",
    )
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
    #: Only changes how the deadline is shown and typed.
    deadline_zone = models.CharField(max_length=64, blank=True, default="")
    late_policy = models.CharField(
        max_length=12, choices=LatePolicy.choices, default=LatePolicy.ACCEPT_LATE
    )
    late_penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    counts_toward_ranking = models.BooleanField(default=False)
    #: Per-tournament scoring settings (the unscored flag, rubric level values). The maximum
    #: points are the rubric's sum, never stored.
    scoring = models.JSONField(default=dict, blank=True)
    order = models.PositiveIntegerField(default=0)
    max_length = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)

    objects = DocumentQuerySet.as_manager()

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "name"], name="documents_document_league_name"
            ),
        ]

    def __str__(self):
        return f"{self.league} {(self.name or 'document').lower()} config"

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
    def is_on(self) -> bool:
        """Whether the document is on; the instance form of ``Document.objects.on()``."""
        return self.requirement != self.Requirement.OFF

    @property
    def is_unscored(self) -> bool:
        """An unscored submission: collected and reviewed, but it gives no number and
        does not feed the ranking. Stored in ``scoring`` next to the other scoring settings."""
        return bool((self.scoring or {}).get("unscored"))


class DocumentType(models.Model):
    """A reusable starting point for documents: the site library (``tournament`` null, edited by
    a superuser) and a tournament's own copies (edited by its hosts). A document made from a type
    copies its settings once; nothing is copied into a tournament by itself."""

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
    #: The longest text answer a team may give, in characters; blank for no limit.
    max_length = models.PositiveIntegerField(null=True, blank=True)
    blocks = models.JSONField(default=list)
    requirement = models.CharField(
        max_length=10, choices=Document.Requirement.choices, default=Document.Requirement.OPTIONAL
    )
    counts_toward_ranking = models.BooleanField(default=False)
    unscored = models.BooleanField(default=False)
    #: Who the template is for: blank for everyone (offered in every league), else a league
    #: type (``League.Type`` value), offered only in that sport's leagues.
    audience = models.CharField(
        max_length=16,
        blank=True,
        default="",
        choices=[("", "Everyone"), *League.Type.choices],
        verbose_name="For",
    )
    #: The review builder's payload (``sync_review_blocks``); empty for no rubric.
    rubric = models.JSONField(default=list, blank=True)
    #: The unscored flag and level values of ``absolute`` scoring; the maximum is the rubric sum.
    scoring = models.JSONField(default=dict, blank=True)
    late_policy = models.CharField(
        max_length=12, choices=Document.LatePolicy.choices, default=Document.LatePolicy.ACCEPT_LATE
    )
    late_penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    deadline_zone = models.CharField(max_length=64, blank=True, default="")
    year = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["tournament_id", "name", "id"]

    def __str__(self):
        return self.name

    def clean(self):
        errors = validate_blocks_shape(self.blocks)
        if errors:
            raise ValidationError({"blocks": errors})


def items_for_team(team, on=False):
    """The documents of ``team``: its league's. ``on`` keeps only those that are on (not Off).
    This is the one resolver: the portal, the hand-in filter and the to-do read it."""
    documents = Document.objects.filter(league_id=team.league_id)
    return documents.on() if on else documents


class Submission(models.Model):
    """One team's hand-in of one document: one row per (team, document). ``enabled`` and
    ``deadline`` (falling back to the document's) gate whether the team can still edit.
    ``answers`` and the ``files`` are the live draft; a Submit copies them into a
    ``SubmissionVersion`` and sets ``submitted_at``. ``late`` and ``penalty_percent`` are set when
    the team submits after the deadline (late hand-ins are accepted and marked); review scoring
    reads the penalty."""

    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="submissions")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="submissions")
    enabled = models.BooleanField(default=True)
    public = models.BooleanField(default=False)
    deadline = models.DateTimeField(null=True, blank=True)
    penalty_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    #: The live draft the team edits (per question, saved as it is typed). Reviewers, scores and
    #: Status never read it: they read the newest ``SubmissionVersion``, written on Submit.
    answers = models.JSONField(default=dict)
    #: ``{question_id: iso timestamp}`` of the last save of each question's draft answer (text
    #: answers and file uploads): the revision a second editor compares against.
    answer_revisions = models.JSONField(default=dict, blank=True)
    #: Time of the last Submit; null = never submitted (missing).
    submitted_at = models.DateTimeField(null=True, blank=True)
    late = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["team", "document"], name="documents_submission_one_per_team_document"
            ),
        ]

    def __str__(self):
        return f"{self.team} document"

    def effective_deadline(self, config):
        """This team's deadline: its own extension, else the document's (None for none)."""
        return self.deadline or config.default_deadline

    def is_late(self, config, *, at=None):
        """Whether a save at ``at`` (default now) is past this team's deadline."""
        deadline = self.effective_deadline(config)
        return bool(deadline) and deadline < (at or timezone.now())

    def is_editable(self, config, *, at=None):
        """Whether the team may save: access is on and the deadline has not passed, or the
        document accepts late hand-ins (marked late); a host's hard close refuses."""
        return self.enabled and (
            not self.is_late(config, at=at) or config.late_policy == Document.LatePolicy.ACCEPT_LATE
        )

    def record_version(self, *, saved_by=None, late=False, at=None):
        """Keep the current answers and file list as a new ``SubmissionVersion``.
        Called on Submit; the files stay in storage while a version refers
        to them (see ``_delete_submission_file``)."""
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

    def submitted_version(self):
        """The newest version: what the team last submitted (None = never submitted). Reviews,
        scores and Status read this, never ``answers``."""
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get("versions")
        if prefetched is not None:
            return prefetched[0] if prefetched else None
        return self.versions.first()

    def has_unsubmitted_changes(self, version=None):
        """Whether the live draft (answers and files) differs from the newest version. A draft
        that was never submitted has no version to differ from: False."""
        version = version or self.submitted_version()
        if version is None:
            return False
        kept = {(f["question_id"], f["name"]) for f in version.files}
        live = {(f.question_id, f.file.name) for f in self.files.all()}
        return self.answers != version.answers or live != kept


class SubmissionVersion(models.Model):
    """One submitted state of a team hand-in: the answers and the file list as
    submitted, with when, by whom (``saved_by`` is the staff member who submitted it viewing as
    the team, None when a team contact did) and whether it was after the deadline. ``files`` is
    ``[{"question_id", "name", "original_name"}]``, ``name`` being the storage name. The newest
    row is what the team last submitted (the live draft may differ); the on-time version is the
    newest one that is not ``late``."""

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
    """One uploaded file answering a file-type question (picture/movie/pdf/zip). Re-uploading
    the same question replaces the file rather than accumulating."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="files")
    question_id = models.CharField(max_length=64)
    file = models.FileField(upload_to=submission_file_path)
    original_name = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "question_id"],
                name="documents_submissionfile_one_per_question",
            ),
        ]

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=SubmissionFile)
def _delete_submission_file(sender, instance, **kwargs):
    """Remove the storage object when a SubmissionFile row is deleted
    (including the delete+recreate upsert on re-upload below). A file any kept version
    refers to stays; ``_delete_version_files`` removes it with the last version."""
    if instance.file.name in _version_file_names(instance.submission_id):
        return
    delete_storage_file_on_commit(instance.file, "submission file")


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
                SubmissionFile(file=entry["name"]).file, "submission version file"
            )


def submission_image_path(instance, filename):
    """media/documents/<tournament_id>/team/<team_id>/<question_id prefix>/inline/<hex>-<filename>

    Only a short random prefix: the image is served through its
    ``access_key`` capability URL, never by storage name, and the full
    path has to fit FileField's 100-char ``max_length``."""
    team = instance.submission.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return (
        f"documents/{team.league.tournament_id}/team/{team.id}/"
        f"{qdir}/inline/{uuid4().hex[:12]}-{filename}"
    )


def _generate_answer_image_key():
    return secrets.token_urlsafe(32)


class SubmissionImage(models.Model):
    """One inline image embedded in an ``input`` answer's rich text through the editor
    (``AnswerImageUploadView``). Unlike ``SubmissionFile`` there is no one-per-question limit,
    and an image removed from the text stays as an unreferenced row."""

    submission = models.ForeignKey(
        Submission, on_delete=models.CASCADE, related_name="answer_images"
    )
    question_id = models.CharField(max_length=64)
    file = models.ImageField(upload_to=submission_image_path)
    #: Capability key for the image-serving URL embedded in the answer HTML.
    #: Unguessable, so the stored HTML needs no signed-in link to show the image.
    access_key = models.CharField(
        max_length=43, unique=True, default=_generate_answer_image_key, editable=False
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.file.name


@receiver(post_delete, sender=SubmissionImage)
def _delete_submission_image(sender, instance, **kwargs):
    delete_storage_file_on_commit(instance.file, "submission image")


class Reviewer(models.Model):
    """Grants ``user`` review rights over one league's document submissions. Review assignments
    hang off this per-league row. A role carrying a reviewer permission is mirrored into these
    rows by :func:`sync_reviewer_rows`, the only place that creates them."""

    user = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="reviewer_grants")
    league = models.ForeignKey("core.League", on_delete=models.CASCADE, related_name="reviewers")
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "league"], name="documents_reviewer_one_per_league"
            ),
        ]

    def __str__(self):
        return f"{self.user} reviews {self.league}"


#: The most of one document a Document reviewer can say they review.
MAX_REVIEW_COUNT = 50


class ReviewOffer(models.Model):
    """How many teams' hand-ins of one document a person can review (Ruling AX). They enter it
    on the volunteer form when they wish a Document reviewer role; organizers on the person
    form. Auto-assign gives them at most ``count`` teams of the document
    (``documents.auto_assign``), and none of a document they have no row for."""

    person = models.ForeignKey(
        "core.Person", on_delete=models.CASCADE, related_name="review_offers"
    )
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="review_offers")
    count = models.PositiveSmallIntegerField(validators=[MaxValueValidator(MAX_REVIEW_COUNT)])

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["person", "document"], name="documents_reviewoffer_one_per_document"
            ),
        ]

    def __str__(self):
        return f"{self.person} reviews up to {self.count} of {self.document}"


class DocumentSettings(models.Model):
    """Per-tournament settings of the documents area: the reviewer conflict-of-interest rules
    that are switched off (``documents.conflicts.RULES`` keys; all are on by default)."""

    tournament = models.OneToOneField(
        "core.Tournament", on_delete=models.CASCADE, related_name="document_settings"
    )
    conflicts_off = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"Document settings of {self.tournament}"


class RankingSettings(models.Model):
    """One league's ranking settings, set on the sport's Ranking page: how its documents count
    (``documents_mode``, ``normalize_to_best``; the weight of each document is
    ``Document.ranking_weight``) and the parts of its Overall ranking (``overall``)."""

    class DocumentsMode(models.TextChoices):
        WEIGHTED = "weighted", "Weighted"
        SUM = "sum", "Sum of points"

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="ranking_settings"
    )
    documents_mode = models.CharField(
        max_length=10, choices=DocumentsMode.choices, default=DocumentsMode.WEIGHTED
    )
    #: Weighted mode: count each document against the league's best team, not its rubric maximum.
    normalize_to_best = models.BooleanField(default=False)
    #: The Overall parts as the sport defines them (Rescue: the percent of each run stage, key
    #: ``stage:<pk>``, and of ``documents``; Soccer: the maximum points of ``documents``,
    #: ``interview``, ``sportsmanship`` and ``community``). A missing key is the sport's default.
    overall = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"Ranking settings of {self.league}"


def sync_reviewer_rows(person, role, *, revoked: bool = False) -> None:
    """Mirror ``person``'s reviewer ``role`` into a ``Reviewer`` row in every league of its sport.

    Each sport has its own reviewer permission (``REVIEWER_ROLES``: ``rescue.reviewer``,
    ``soccer.reviewer``, ``onstage.reviewer``) covering every league of that sport. Called after
    such a role is assigned, after a league is created, and (``revoked=True``, the assignment
    already deleted) after one is taken back; then the sport's rows (and their review
    assignments) go, unless another of the person's roles still carries the permission. Rows
    belong to a sign-in account: a person without one is skipped.
    """
    if person.user_id is None or role.permission not in REVIEWER_ROLES.values():
        return
    league_ids = set(
        League.objects.filter(
            tournament_id=person.tournament_id, league_type=ROLES[role.permission].sport
        ).values_list("pk", flat=True)
    )
    if held_permissions(person=person, role__permission=role.permission).exists():
        Reviewer.objects.bulk_create(
            [Reviewer(user_id=person.user_id, league_id=league_id) for league_id in league_ids],
            ignore_conflicts=True,
        )
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing writer logged.
        log_bulk(
            not_yet_logged(
                Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids)
            ),
            action=LogEntry.Action.CREATE,
            changes_for=created_changes,
        )
    elif revoked:
        Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids).delete()
        _sync_coverage_in(league_ids)


def reviewer_league_ids(person) -> set[int]:
    """The leagues of the sports ``person``'s reviewer roles cover: where their account holds the
    ``Reviewer`` rows those roles gave."""
    from core.people.models import RoleAssignment

    keys = RoleAssignment.objects.filter(
        person=person, role__permission__in=REVIEWER_ROLES.values()
    ).values_list("role__permission", flat=True)
    sports = {ROLES[key].sport for key in keys}
    if not sports:
        return set()
    return set(
        League.objects.filter(
            tournament_id=person.tournament_id, league_type__in=sports
        ).values_list("pk", flat=True)
    )


def drop_reviewer_rows(person) -> None:
    """Remove the ``Reviewer`` rows ``person``'s reviewer roles gave their current account,
    before the account is unlinked (``core.people.service.set_account``)."""
    if person.user_id is None or person.pk is None:
        return
    league_ids = reviewer_league_ids(person)
    if not league_ids:
        return
    Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids).delete()
    _sync_coverage_in(league_ids)


def move_reviewer_rows(person, user) -> None:
    """Hand the ``Reviewer`` rows ``person``'s reviewer roles gave their current account to
    ``user``, the account they sign in with from now on (``core.people.service.set_account``): the
    review assignments stay, and the reviews the old account wrote there go along (where
    ``user`` has not reviewed that hand-in itself), so they keep counting."""
    if person.user_id is None or person.pk is None:
        return
    league_ids = reviewer_league_ids(person)
    if not league_ids:
        return
    old = person.user_id
    held = {
        row.league_id: row for row in Reviewer.objects.filter(user=user, league_id__in=league_ids)
    }
    for row in Reviewer.objects.filter(user_id=old, league_id__in=league_ids):
        target = held.get(row.league_id)
        if target is None:
            row.user = user
            row.save(update_fields=["user"])
            continue
        # ``user`` reviews this league already: its row takes the assignments it lacks.
        for assignment in row.block_assignments.all():
            if not ReviewAssignment.objects.filter(
                review_block_id=assignment.review_block_id,
                reviewer=target,
                team_id=assignment.team_id,
            ).exists():
                assignment.reviewer = target
                assignment.save(update_fields=["reviewer"])
        row.delete()
    own = Review.objects.filter(
        reviewer=user, submission__document__league_id__in=league_ids
    ).values("submission_id")
    for review in Review.objects.filter(
        reviewer_id=old, submission__document__league_id__in=league_ids
    ).exclude(submission_id__in=own):
        review.reviewer = user
        review.save(update_fields=["reviewer"])
    _sync_coverage_in(league_ids)


def _sync_coverage_in(league_ids) -> None:
    """Re-read who covers which team in the documents of ``league_ids`` (the assignments of a
    revoked reviewer are gone)."""
    from documents.coverage import sync_coverage

    for config in Document.objects.filter(league_id__in=league_ids):
        sync_coverage(config)


class Review(models.Model):
    """One reviewer's scoring of one team's document submission, upserted on save: one row per
    (submission, reviewer). ``scores`` maps question ids to the reviewer's raw numeric rating
    of a ``scale`` question. ``submitted_at`` stays empty while the reviewer saves partial
    progress; only submitted reviews count toward ``compute_document_scores``. The penalty is
    ``Submission.penalty_percent``, applied once per team, never per reviewer.
    """

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="reviews")
    scores = models.JSONField(default=dict)
    #: Free text for the organizers only: ``{str(review_block.id): text, "overall": text}``.
    comments = models.JSONField(default=dict, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    #: The newest version of the hand-in when the reviewer last saved or submitted.
    reviewed_version = models.ForeignKey(
        "SubmissionVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    #: Any reopen (a team's resubmission or an organizer's reopen).
    reopened_at = models.DateTimeField(null=True, blank=True)
    #: Last time a team's resubmission touched this review (the daily digest reads it).
    changed_at = models.DateTimeField(null=True, blank=True)
    conflict_declared_at = models.DateTimeField(null=True, blank=True)
    conflict_reason = models.TextField(blank=True, default="")
    reopen_requested_at = models.DateTimeField(null=True, blank=True)
    #: The reviewer no longer covers this team through assignments: kept, but not counted.
    unassigned_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "reviewer"], name="documents_review_one_per_reviewer"
            ),
        ]

    def __str__(self):
        return f"{self.reviewer} review of {self.submission}"


class ReviewBlock(models.Model):
    """A scorable rubric section within one league's review configuration.

    ``client_key`` is minted once by the browser-side builder (``static/js/review_builder.js``)
    and never regenerated: it is the stable identity ``sync_review_blocks`` diffs the posted
    tree against on every save, since a block added client-side has no pk yet."""

    #: The document this rubric section belongs to; its league is ``document.league``.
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
                fields=["document", "client_key"], name="documents_reviewblock_one_per_key"
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.document.league})"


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
    #: Rubric levels, ranges of points: ``[{"points": ..., "to": ..., "description": ...}]``
    #: (``to`` is optional).
    #: ``None`` keeps the integer scale.
    levels = models.JSONField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "client_key"], name="documents_reviewquestion_one_per_key"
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
                name="documents_assignment_one_per_reviewer_block_team",
            ),
            models.UniqueConstraint(
                fields=["review_block", "reviewer"],
                condition=models.Q(team__isnull=True),
                name="documents_assignment_one_per_reviewer_block_all",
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
            and self.team.league_id != self.review_block.document.league_id
        ):
            raise ValidationError({"team": "Team must belong to the review block's league."})
        if (
            self.reviewer_id
            and self.review_block_id
            and self.reviewer.league_id != self.review_block.document.league_id
        ):
            raise ValidationError(
                {"reviewer": "Reviewer must be granted for the same league as this block."}
            )


for _model, _path in (
    # Team documents and their review: the answers are logged in full (the old text
    # must stay available); the Activity page shows long values collapsed.
    (Document, "tournament"),
    (SubmissionFile, "submission__team__league__tournament"),
    (Reviewer, "league__tournament"),
    (Review, "submission__team__league__tournament"),
    (ReviewBlock, "document__league__tournament"),
    (ReviewQuestion, "review_block__document__league__tournament"),
    (ReviewAssignment, "review_block__document__league__tournament"),
    (ReviewOffer, "document__tournament"),
    # Cabinet files are logged too (user, 2026-11-08); the site template library
    # (DocumentType) is not.
    (CabinetFile, "tournament"),
    (DocumentSettings, "tournament"),
    (RankingSettings, "league__tournament"),
):
    audit_register(_model, tournament=_path)
# The per-question revision stamps change on every autosave; the answers themselves are logged.
audit_register(
    Submission, tournament="team__league__tournament", exclude_fields=["answer_revisions"]
)


@receiver(post_save, sender=League)
def _new_league_gets_reviewer_rows(sender, instance, created, raw=False, **kwargs):
    """Reviewer roles cover leagues created after them, whichever path creates the league."""
    if created and not raw and instance.league_type in REVIEWER_ROLES:
        for assignment in held_permissions(
            person__tournament_id=instance.tournament_id,
            person__user__isnull=False,
            role__permission=REVIEWER_ROLES[instance.league_type],
        ).select_related("person", "role"):
            sync_reviewer_rows(assignment.person, assignment.role)


@receiver(post_delete, sender="core.RoleAssignment")
def _taken_role_loses_reviewer_rows(sender, instance, **kwargs):
    """However an assignment goes (taken back, or with its person or role), a reviewer role
    takes its reviewer rows (and their reviews) with it. Cascades delete assignments before
    their person and role, so both can still be read here."""
    from core.models import Person, Role

    role = Role.objects.filter(pk=instance.role_id).first()
    if role is None or role.permission not in REVIEWER_ROLES.values():
        return
    person = Person.objects.filter(pk=instance.person_id).first()
    if person is not None:
        sync_reviewer_rows(person, role, revoked=True)
