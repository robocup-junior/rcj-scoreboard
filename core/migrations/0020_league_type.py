from django.db import migrations, models


def backfill_soccer_league_scoring(apps, schema_editor):
    League = apps.get_model("core", "League")
    for league in League.objects.select_related("tournament").all():
        changed = False
        if league.league_type != "soccer":
            league.league_type = "soccer"
            changed = True
        if league.points_win is None:
            league.points_win = league.tournament.points_win
            changed = True
        if league.points_draw is None:
            league.points_draw = league.tournament.points_draw
            changed = True
        if league.points_loss is None:
            league.points_loss = league.tournament.points_loss
            changed = True
        if changed:
            league.save(update_fields=["league_type", "points_win", "points_draw", "points_loss"])


def noop_reverse(apps, schema_editor):
    # Leaves the copied points on the leagues: after a rollback they are
    # indistinguishable from points set explicitly, which is harmless because
    # the pre-0020 code reads the tournament's points and ignores league ones.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0019_user_external_ref_blank"),
    ]

    operations = [
        migrations.AddField(
            model_name="league",
            name="league_type",
            field=models.CharField(
                choices=[
                    ("soccer", "Soccer"),
                    ("rescue", "Rescue"),
                    ("onstage", "OnStage"),
                ],
                default="soccer",
                help_text="Competition family this league belongs to.",
                max_length=16,
            ),
        ),
        migrations.RunPython(backfill_soccer_league_scoring, noop_reverse),
        migrations.AddConstraint(
            model_name="league",
            constraint=models.CheckConstraint(
                condition=models.Q(league_type__in=["soccer", "rescue", "onstage"]),
                name="core_league_type_valid",
            ),
        ),
    ]
