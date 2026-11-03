from django.db import migrations

BATCH = 1000


def backfill(apps, schema_editor):
    """Copy the sport (from the team's league) and the team's name onto existing mail.

    Mail whose team is already gone (``team`` is NULL) cannot be recovered and stays
    blank: hosts and admins still see it, committees do not.
    """
    OutboundEmail = apps.get_model("core", "OutboundEmail")
    Team = apps.get_model("core", "Team")
    teams = {
        pk: (name, league_type)
        for pk, name, league_type in Team.objects.filter(
            pk__in=OutboundEmail.objects.exclude(team=None).values("team_id")
        ).values_list("pk", "name", "league__league_type")
    }
    pending = []
    rows = OutboundEmail.objects.exclude(team=None).only("pk", "team_id", "sport", "team_name")
    for mail in rows.iterator(chunk_size=BATCH):
        name, sport = teams.get(mail.team_id, ("", ""))
        mail.team_name, mail.sport = name, sport or ""
        pending.append(mail)
        if len(pending) >= BATCH:
            OutboundEmail.objects.bulk_update(pending, ["team_name", "sport"])
            pending = []
    if pending:
        OutboundEmail.objects.bulk_update(pending, ["team_name", "sport"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0042_outboundemail_sport_team_name"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
