"""A team's hand-in of a document: its draft, submitted versions, files and inline images."""

import secrets
from uuid import uuid4

from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from core.storage import delete_storage_file_on_commit
from documents.models.blocks import UPLOAD_PATH_QUESTION_ID_CHARS
from documents.models.document import Document


def submission_file_path(instance, filename):
    """media/documents/<tournament_id>/team/<team_id>/<question_id prefix>/<filename>

    See ``UPLOAD_PATH_QUESTION_ID_CHARS`` for why only a prefix of the id is used."""
    team = instance.submission.team
    qdir = instance.question_id[:UPLOAD_PATH_QUESTION_ID_CHARS]
    return f"documents/{team.league.tournament_id}/team/{team.id}/{qdir}/{filename}"


class Submission(models.Model):
    """One team's hand-in of one document: one row per (team, document). ``enabled`` and
    ``deadline`` (falling back to the document's) gate whether the team can still edit.
    ``answers`` and the ``files`` are the live draft; a Submit copies them into a
    ``SubmissionVersion`` and sets ``submitted_at``. ``late`` and ``penalty_percent`` say whether
    that last Submit was after the deadline (late hand-ins are accepted and marked;
    ``documents.submit.submit``); review scoring reads the penalty."""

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
        return f"{self.submission} version {self.saved_at:%-d %b %Y %H:%M %Z}"

    def files_for(self, question_id):
        """The files kept for ``question_id``, in the order the team added them."""
        return [f for f in self.files if f["question_id"] == question_id]


def newest_version_prefetch():
    """Prefetches ``versions`` with the newest one only, all that ``Submission.submitted_version``
    reads: the older ones hold the answers in full."""
    newest = SubmissionVersion.objects.filter(submission=models.OuterRef("submission"))
    return models.Prefetch(
        "versions",
        queryset=SubmissionVersion.objects.filter(
            pk=models.Subquery(newest.order_by("-saved_at", "-pk").values("pk")[:1])
        ),
    )


def _version_file_names(submission_id):
    names = set()
    for files in SubmissionVersion.objects.filter(submission_id=submission_id).values_list(
        "files", flat=True
    ):
        names.update(f["name"] for f in files)
    return names


class SubmissionFile(models.Model):
    """One uploaded file answering a ``file`` question; a question holds as many as its
    ``max_files`` allows."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="files")
    question_id = models.CharField(max_length=64)
    file = models.FileField(upload_to=submission_file_path)
    original_name = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=SubmissionFile)
def _delete_submission_file(sender, instance, **kwargs):
    """Remove the storage object when a SubmissionFile row is deleted
    (including the replacement of the one file of a question). A file any kept version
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
