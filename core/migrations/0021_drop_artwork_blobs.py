"""The artwork blob columns go, and the file columns take their names (#751).

``0014_artwork_files`` moved the artwork into files and left the blob columns
``core_badgekind.artwork`` and ``core_standingstemplate.background`` in the database, out of the
model state. Each comes back into the state under another name, so that ``RemoveField`` drops
it; then the file column is renamed onto the name it left. The four file columns lose the
database default 0014 gave them for the release before it, which cannot run on this schema.
Going back adds the blob columns again, empty.
"""

from django.db import migrations, models

import core.artwork_files


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0020_backuprun"),
    ]

    operations = [
        # The blob columns as 0014 left them. They exist already: only the state learns of them.
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="badgekind",
                    name="artwork_blob",
                    field=models.BinaryField(
                        blank=True, db_column="artwork", db_default=b"", default=b""
                    ),
                ),
                migrations.AddField(
                    model_name="standingstemplate",
                    name="background_blob",
                    field=models.BinaryField(db_column="background", db_default=b""),
                ),
            ],
        ),
        migrations.RemoveField(model_name="badgekind", name="artwork_blob"),
        migrations.RemoveField(model_name="standingstemplate", name="background_blob"),
        # Without db_column the columns artwork_file and background_file are renamed.
        migrations.AlterField(
            model_name="badgekind",
            name="artwork",
            field=models.FileField(
                blank=True, default="", max_length=255, upload_to=core.artwork_files.badge_path
            ),
        ),
        migrations.AlterField(
            model_name="standingstemplate",
            name="background",
            field=models.FileField(
                default="", max_length=255, upload_to=core.artwork_files.standings_path
            ),
        ),
        migrations.AlterField(
            model_name="badgekind",
            name="artwork_original",
            field=models.FileField(
                blank=True, default="", max_length=255, upload_to=core.artwork_files.badge_path
            ),
        ),
        migrations.AlterField(
            model_name="standingstemplate",
            name="original",
            field=models.FileField(
                blank=True,
                default="",
                max_length=255,
                upload_to=core.artwork_files.standings_path,
            ),
        ),
    ]
