from django.db import migrations, models
from django.db.models import Max

from core.activity.migration_audit import summary

TOURNAMENT_NUMBERS_NOTE = (
    "Match numbers are now unique in the tournament (soccer.migrations.0055_match_number)."
)


def back_fill_counter(apps, schema_editor):
    """``ScheduleTemplate.last_match_number`` starts at the tournament's highest number."""
    Match = apps.get_model("soccer", "Match")
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    tops = (
        Match.objects.filter(number__isnull=False)
        .values("stage__league__tournament_id")
        .annotate(top=Max("number"))
    )
    for row in tops:
        ScheduleTemplate.objects.filter(tournament_id=row["stage__league__tournament_id"]).update(
            last_match_number=row["top"]
        )


def number_matches(apps, schema_editor):
    """Give every match a number that is unique in its tournament (ID-1 a, ID-2 a).

    Per tournament, in this order: league order, stage order, sequence, pk; byes get none.
    A tournament whose matches already have distinct ``sequence`` values keeps them as
    the numbers (its printed sheets and links stay right); every other tournament is
    numbered 1..N in that order. One audit entry per renumbered tournament says so.
    """
    Match = apps.get_model("soccer", "Match")
    Tournament = apps.get_model("core", "Tournament")
    for tournament in Tournament.objects.all():
        rows = list(
            Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
            .order_by("stage__league__order", "stage__order", "sequence", "pk")
            .values_list("pk", "sequence")
        )
        if not rows:
            continue
        sequences = [sequence for _, sequence in rows]
        keep = len(set(sequences)) == len(sequences)
        for index, (pk, sequence) in enumerate(rows, start=1):
            Match.objects.filter(pk=pk).update(number=sequence if keep else index)
        if keep:
            continue
        summary(
            apps,
            tournament_id=tournament.pk,
            changes={"match numbers": [f"{len(rows)} matches", f"numbered 1 to {len(rows)}"]},
            note=TOURNAMENT_NUMBERS_NOTE,
            migration="soccer.0055_match_number",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0054_rest_threshold_minutes"),
        ("core", "0037_stageround_paired_at"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="match",
            name="number",
            field=models.PositiveIntegerField(
                blank=True,
                db_index=True,
                help_text=(
                    "The match number, unique in the tournament (byes have none). Given out "
                    "when the fixtures are made; never renumbered. Checked on save "
                    "(soccer.match_numbers)."
                ),
                null=True,
            ),
        ),
        migrations.RunPython(number_matches, migrations.RunPython.noop),
        migrations.AddField(
            model_name="scheduletemplate",
            name="last_match_number",
            field=models.PositiveIntegerField(
                default=0,
                editable=False,
                help_text=(
                    "The highest match number ever given out in this tournament. Counts up "
                    "only, so a deleted match's number is never handed out again "
                    "(soccer.match_numbers). Not audited: like Match.version it changes on "
                    "every new match."
                ),
            ),
        ),
        migrations.RunPython(back_fill_counter, migrations.RunPython.noop),
    ]
