import secrets
from collections import Counter

from django.db import migrations, models


def token_to_team(apps, schema_editor):
    """A team that had a portal profile keeps that link: its token goes to ``Team.portal_token``
    (core 0064 gave every team a fresh one). Record the preservation separately, without
    exposing either token."""
    Profile = apps.get_model("rescue", "RescueTeamProfile")
    Team = apps.get_model("core", "Team")
    counts = Counter()
    for team_id, token, tournament_id in Profile.objects.exclude(
        access_token__isnull=True
    ).values_list("team_id", "access_token", "team__league__tournament_id"):
        Team.objects.filter(pk=team_id).update(portal_token=token)
        counts[tournament_id] += 1
    _log_preserved_links(apps, counts, reverse=False)


def token_to_profile(apps, schema_editor):
    """Reverse: the profiles get their team's token back."""
    Profile = apps.get_model("rescue", "RescueTeamProfile")
    Team = apps.get_model("core", "Team")
    tokens = dict(Team.objects.values_list("pk", "portal_token"))
    counts = Counter()
    # Only the ids are read (the league is joined for its tournament, never selected whole): a
    # later core migration may add League columns that this reverse step must not depend on.
    for pk, team_id, tournament_id in list(
        Profile.objects.values_list("pk", "team_id", "team__league__tournament_id")
    ):
        counts[tournament_id] += 1
        Profile.objects.filter(pk=pk).update(
            access_token=tokens.get(team_id) or secrets.token_urlsafe(32)
        )
    _log_preserved_links(apps, counts, reverse=True)


def _log_preserved_links(apps, counts, *, reverse):
    from core.activity import migration_audit

    for tournament_id, count in counts.items():
        migration_audit.summary(
            apps,
            tournament_id=tournament_id,
            changes={"team_portal_tokens": ["[redacted]", "[redacted]"]},
            note=f"{count} existing team portal links preserved"
            + (" (reverse migration)" if reverse else ""),
            migration="rescue.0016_remove_rescueteamprofile_access_token",
        )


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
