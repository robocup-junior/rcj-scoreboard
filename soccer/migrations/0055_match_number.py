from django.db import migrations, models

TOURNAMENT_NUMBERS_NOTE = (
    "Match numbers are now unique in the tournament (soccer.migrations.0055_match_number)."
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
    LogEntry = apps.get_model("auditlog", "LogEntry")
    ContentType = apps.get_model("contenttypes", "ContentType")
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
        content_type = ContentType.objects.filter(app_label="core", model="tournament").first()
        if content_type is None:
            continue
        LogEntry.objects.create(
            content_type=content_type,
            object_pk=str(tournament.pk),
            object_id=tournament.pk,
            object_repr=str(tournament.pk),
            action=1,
            changes={"match numbers": [f"{len(rows)} matches", f"numbered 1 to {len(rows)}"]},
            additional_data={"tournament_id": tournament.pk, "note": TOURNAMENT_NUMBERS_NOTE},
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
    ]
