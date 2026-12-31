from django.db import migrations, models

from core.activity.migration_audit import summary

# The league catalogue's forfeit goals as of this migration (``core.league_catalog``), frozen:
# 10 for the standard soccer leagues, 3 for the SuperTeam leagues. A league is matched by its
# catalogue key, else by its name or a retired name, as ``catalog_entry_for`` does.
_STANDARD, _SUPERTEAM = 10, 3
_BY_KEY = {
    "soccer_infrared": _STANDARD,
    "soccer_vision": _STANDARD,
    "soccer_entry_standard_kit": _STANDARD,
    "soccer_entry_infrared": _STANDARD,
    "soccer_superteam": _SUPERTEAM,
    "soccer_superteam_infrared": _SUPERTEAM,
}
_BY_NAME = {
    **dict.fromkeys(
        (
            "soccer infrared",
            "soccer lightweight",
            "lightweight",
            "soccer vision",
            "soccer open",
            "open",
            "soccer entry standard kit",
            "soccer 1v1 entry standard kit",
            "entry standard kit",
            "1:1 standard kit",
            "soccer entry infrared",
            "soccer entry lightweight",
            "soccer 1v1 entry lightweight",
            "entry lightweight",
            "1:1 lightweight",
        ),
        _STANDARD,
    ),
    **dict.fromkeys(
        ("soccer superteam vision", "soccer superteam", "soccer superteam infrared"), _SUPERTEAM
    ),
}


def _catalogue_goals(league):
    if league.catalog_key in _BY_KEY:
        return _BY_KEY[league.catalog_key]
    return _BY_NAME.get(" ".join((league.name or "").split()).casefold())


def fill_forfeit_goals(apps, schema_editor):
    """Existing soccer leagues of the catalogue get its forfeit goals; a league the catalogue
    does not know keeps the setting empty, so its forfeits are typed as before."""
    League = apps.get_model("core", "League")
    filled = {}
    for league in League.objects.filter(league_type="soccer").order_by("tournament_id", "order"):
        goals = _catalogue_goals(league)
        if goals is None:
            continue
        League.objects.filter(pk=league.pk).update(forfeit_goals=goals)
        filled.setdefault(league.tournament_id, {})[
            f"{league.abbrev}: goals awarded for a forfeit"
        ] = [None, goals]
    for tournament_id, changes in filled.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes=changes,
            note=(
                "Set the goals awarded for a forfeit from the league catalogue: 10 for the "
                "standard soccer leagues, 3 for the SuperTeam leagues."
            ),
            migration="core.0032_league_forfeit_goals",
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0031_screen_last_seen_at")]

    operations = [
        migrations.AddField(
            model_name="league",
            name="forfeit_goals",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text=(
                    "Goals credited to the other team when a match is forfeited (the forfeiting "
                    "team gets 0). Empty: the goals are typed with each forfeit."
                ),
                null=True,
            ),
        ),
        migrations.RunPython(fill_forfeit_goals, migrations.RunPython.noop),
    ]
