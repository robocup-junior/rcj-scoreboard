from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0053_tournament_setup_template"),
    ]

    operations = [
        migrations.AddField(
            model_name="field",
            name="is_test",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "A table for testing robots, not for matches. Auto-place never uses it; a "
                    "host can still put a match on it by hand, after a warning."
                ),
                verbose_name="Test table",
            ),
        ),
    ]
