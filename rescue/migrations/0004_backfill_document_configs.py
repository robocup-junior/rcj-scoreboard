"""Step 2 of 3: point every team document and review block at its league's ``document`` config
(creating a disabled one where a league has documents or blocks but no config row)."""

from django.db import migrations


def _config_for(Config, league_id, tournament_id, cache):
    config_id = cache.get(league_id)
    if config_id is None:
        config, _ = Config.objects.get_or_create(
            league_id=league_id, kind="document", defaults={"tournament_id": tournament_id}
        )
        config_id = cache[league_id] = config.pk
    return config_id


def backfill_configs(apps, schema_editor):
    Config = apps.get_model("rescue", "RescueDocumentConfig")
    TeamDocument = apps.get_model("rescue", "RescueTeamDocument")
    ReviewBlock = apps.get_model("rescue", "RescueReviewBlock")
    cache = {}
    for league_id, pk in Config.objects.filter(kind="document").values_list("league_id", "pk"):
        cache[league_id] = pk
    for document in TeamDocument.objects.select_related("profile__team__league").iterator():
        league = document.profile.team.league
        document.config_id = _config_for(Config, league.pk, league.tournament_id, cache)
        document.save(update_fields=["config"])
    for block in ReviewBlock.objects.select_related("league").iterator():
        block.config_id = _config_for(Config, block.league_id, block.league.tournament_id, cache)
        block.save(update_fields=["config"])


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0003_document_kinds"),
    ]

    operations = [migrations.RunPython(backfill_configs, migrations.RunPython.noop)]
