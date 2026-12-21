"""Badge kind artwork and the standings template background move from blobs to files (#748).

The PNG each row rendered with is written under MEDIA_ROOT with the name ``core.artwork_files``
gives a new upload, and the row keeps that name. Rows stored before have no original upload:
``artwork_original`` and ``original`` stay empty. The blob columns stay in the
database, unused, for a later merge to drop. Going back reads each file into the blob again; the
files and the originals' columns are left out of that (the files stay on disk).
"""

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import migrations, models

import core.artwork_files

#: Rows per round trip: each holds a PNG of up to a few MB.
CHUNK = 20


def _to_files(apps, schema_editor):
    BadgeKind = apps.get_model("core", "BadgeKind")
    StandingsTemplate = apps.get_model("core", "StandingsTemplate")
    kinds = BadgeKind.objects.exclude(artwork=b"").only("tournament_id", "key", "artwork")
    for kind in kinds.iterator(chunk_size=CHUNK):
        path = core.artwork_files.badge_path(kind, "artwork.png")
        name = default_storage.save(path, ContentFile(bytes(kind.artwork)))
        BadgeKind.objects.filter(pk=kind.pk).update(artwork_file=name)
    templates = StandingsTemplate.objects.only("tournament_id", "background")
    for template in templates.iterator(chunk_size=CHUNK):
        path = core.artwork_files.standings_path(template, "artwork.png")
        name = default_storage.save(path, ContentFile(bytes(template.background)))
        StandingsTemplate.objects.filter(pk=template.pk).update(background_file=name)


def _read(name):
    try:
        with default_storage.open(name, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        raise RuntimeError(
            f"Cannot move {name} back into the database: the file is missing. Restore the media "
            "snapshot taken with the database dump (docs/runbook-restore.md), then migrate again."
        ) from None


def _to_blobs(apps, schema_editor):
    BadgeKind = apps.get_model("core", "BadgeKind")
    StandingsTemplate = apps.get_model("core", "StandingsTemplate")
    for kind in BadgeKind.objects.exclude(artwork_file="").only("artwork_file").iterator():
        BadgeKind.objects.filter(pk=kind.pk).update(artwork=_read(kind.artwork_file.name))
    # A kind whose artwork the host removed under this release keeps its old blob: clear it.
    BadgeKind.objects.filter(artwork_file="").exclude(artwork=b"").update(artwork=b"")
    # A template the previous release added after 0014 has no file but has its blob: keep it.
    templates = StandingsTemplate.objects.exclude(background_file="").only("background_file")
    for template in templates.iterator():
        data = _read(template.background_file.name)
        StandingsTemplate.objects.filter(pk=template.pk).update(background=data)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0013_accommodation"),
    ]

    operations = [
        # db_default on the four file columns: the previous release leaves them out of its
        # INSERT while a deploy or a rollback runs. _to_files fills in each existing row's file.
        migrations.AddField(
            model_name="badgekind",
            name="artwork_file",
            field=models.FileField(
                blank=True,
                db_default="",
                default="",
                max_length=255,
                upload_to=core.artwork_files.badge_path,
            ),
        ),
        migrations.AddField(
            model_name="badgekind",
            name="artwork_original",
            field=models.FileField(
                blank=True,
                db_default="",
                default="",
                max_length=255,
                upload_to=core.artwork_files.badge_path,
            ),
        ),
        migrations.AddField(
            model_name="standingstemplate",
            name="background_file",
            field=models.FileField(
                db_default="",
                default="",
                max_length=255,
                upload_to=core.artwork_files.standings_path,
            ),
        ),
        migrations.AddField(
            model_name="standingstemplate",
            name="original",
            field=models.FileField(
                blank=True,
                db_default="",
                default="",
                max_length=255,
                upload_to=core.artwork_files.standings_path,
            ),
        ),
        migrations.RunPython(_to_files, _to_blobs),
        # The blob columns stay, unused, until a later merge drops them (AGENTS.md: two merges),
        # so the previous release still runs after a rollback. They get a database default,
        # because the code no longer writes them, and leave the model state. The file fields
        # take the old names and keep their own columns until that merge renames them.
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.AlterField(
                    model_name="badgekind",
                    name="artwork",
                    field=models.BinaryField(blank=True, default=b"", db_default=b""),
                ),
                migrations.AlterField(
                    model_name="standingstemplate",
                    name="background",
                    field=models.BinaryField(db_default=b""),
                ),
            ],
            state_operations=[
                migrations.RemoveField(model_name="badgekind", name="artwork"),
                migrations.RemoveField(model_name="standingstemplate", name="background"),
                migrations.RenameField(
                    model_name="badgekind", old_name="artwork_file", new_name="artwork"
                ),
                migrations.RenameField(
                    model_name="standingstemplate",
                    old_name="background_file",
                    new_name="background",
                ),
                migrations.AlterField(
                    model_name="badgekind",
                    name="artwork",
                    field=models.FileField(
                        blank=True,
                        db_column="artwork_file",
                        db_default="",
                        default="",
                        max_length=255,
                        upload_to=core.artwork_files.badge_path,
                    ),
                ),
                migrations.AlterField(
                    model_name="standingstemplate",
                    name="background",
                    field=models.FileField(
                        db_column="background_file",
                        db_default="",
                        default="",
                        max_length=255,
                        upload_to=core.artwork_files.standings_path,
                    ),
                ),
            ],
        ),
    ]
