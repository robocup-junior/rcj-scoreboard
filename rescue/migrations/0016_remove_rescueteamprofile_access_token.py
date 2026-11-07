import secrets

from django.db import migrations, models


def token_to_team(apps, schema_editor):
    """A team that had a portal profile keeps that link: its token goes to ``Team.portal_token``
    (core 0064 gave every team a fresh one). The tokens are masked secrets, so there is no
    audit entry to write about them; core 0064 recorded that every team has a link."""
    Profile = apps.get_model("rescue", "RescueTeamProfile")
    Team = apps.get_model("core", "Team")
    for team_id, token in Profile.objects.exclude(access_token__isnull=True).values_list(
        "team_id", "access_token"
    ):
        Team.objects.filter(pk=team_id).update(portal_token=token)


def token_to_profile(apps, schema_editor):
    """Reverse: the profiles get their team's token back."""
    Profile = apps.get_model("rescue", "RescueTeamProfile")
    Team = apps.get_model("core", "Team")
    tokens = dict(Team.objects.values_list("pk", "portal_token"))
    for profile in Profile.objects.all():
        profile.access_token = tokens.get(profile.team_id) or secrets.token_urlsafe(32)
        profile.save(update_fields=["access_token"])


class Migration(migrations.Migration):
    """The portal token moved to ``core.Team.portal_token`` (TM-01: the link exists with the
    team)."""

    dependencies = [
        ("core", "0064_team_portal_token"),
        ("rescue", "0015_documentconfig_scope"),
    ]

    operations = [
        # Loosen the column first, so the reverse can put it back row by row.
        migrations.AlterField(
            model_name="rescueteamprofile",
            name="access_token",
            field=models.CharField(max_length=43, null=True),
        ),
        migrations.RunPython(token_to_team, token_to_profile),
        migrations.RemoveField(model_name="rescueteamprofile", name="access_token"),
    ]
