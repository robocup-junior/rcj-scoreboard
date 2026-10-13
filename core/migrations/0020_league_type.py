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


def restore_inherited_points(apps, schema_editor):
    """Undo the backfill: before 0020, NULL league points fall back to the
    tournament's. A league value equal to the tournament's is
    indistinguishable from an inherited one and scores the same, so set it
    back to NULL to restore that fallback."""
    League = apps.get_model("core", "League")
    for league in League.objects.select_related("tournament"):
        changed = []
        for field in ("points_win", "points_draw", "points_loss"):
            if getattr(league, field) == getattr(league.tournament, field):
                setattr(league, field, None)
                changed.append(field)
        if changed:
            league.save(update_fields=changed)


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
        migrations.RunPython(backfill_soccer_league_scoring, restore_inherited_points),
        migrations.AddConstraint(
            model_name="league",
            constraint=models.CheckConstraint(
                condition=models.Q(league_type__in=["soccer", "rescue", "onstage"]),
                name="core_league_type_valid",
            ),
        ),
    ]
