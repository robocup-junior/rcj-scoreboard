"""Cabinet: files shared with a league's, a team's, a sport's or every team."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from core.models import League
from core.storage import delete_storage_file_on_commit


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
            raise ValidationError({"sport": "Unknown sport."})  # not translated
        if (
            self.league_id
            and self.tournament_id
            and self.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {
                    "league": "League must belong to the same tournament as the file."  # not translated
                }
            )
        if (
            self.team_id
            and self.tournament_id
            and self.team.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"team": "Team must belong to the same tournament as the file."}  # not translated
            )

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
