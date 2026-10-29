# Merge migration: #344 (0027_logentry_tournament_index -> 0028_userpreference) and #337
# (0027_region_slugs_in_code) both branch from 0026.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_region_slugs_in_code"),
        ("core", "0028_userpreference"),
    ]

    operations = []
