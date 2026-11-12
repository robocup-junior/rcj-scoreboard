"""Match publication: ``visibility`` (internal or published), ``published_at``, the
per-match placeholder switch and the "publish this one too?" prompt flag (2026-11-03)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0061_referee_wants_and_preference"),
    ]

    operations = [
        migrations.AddField(
            model_name="match",
            name="visibility",
            field=models.CharField(
                choices=[
                    ("internal", "Internal (staff only)"),
                    (
                        "published",
                        "Published (teams, notifications, calendars, public schedule)",
                    ),
                ],
                default="internal",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="match",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="match",
            name="hide_placeholders",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Show an empty slot as 'Opponent to be decided' instead of its placeholder "
                    "('Winner SF1'). Only matters while a side has no team."
                ),
            ),
        ),
        migrations.AddField(
            model_name="match",
            name="publish_prompt_pending",
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name="match",
            constraint=models.CheckConstraint(
                condition=models.Q(visibility__in=["internal", "published"]),
                name="soccer_match_visibility_valid",
            ),
        ),
    ]
