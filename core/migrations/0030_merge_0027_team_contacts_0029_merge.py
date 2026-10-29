# Merge migration: #359 (0027_team_contacts) also branches from 0026, beside the
# #344/#337 branches joined in 0029.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_team_contacts"),
        ("core", "0029_merge_0027_region_slugs_in_code_0028_userpreference"),
    ]

    operations = []
