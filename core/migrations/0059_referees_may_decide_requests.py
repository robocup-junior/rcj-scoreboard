from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0058_logentry_involves_gin"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="referees_may_decide_requests",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "Every referee of the tournament may accept or decline a volunteer request, "
                    "so people can be added as they show up. Like any approver who is not a "
                    "host, a referee can only give the roles they hold themselves."
                ),
                verbose_name="Referees may decide volunteer requests",
            ),
        ),
    ]
