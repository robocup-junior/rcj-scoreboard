# Merge migration: #354/#355 (0027_volunteer_manager, 0028_user_nav_sport_order) also
# branch from 0026, beside the #344/#337/#359 branches joined in 0030.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0028_user_nav_sport_order"),
        ("core", "0030_merge_0027_team_contacts_0029_merge"),
    ]

    operations = []
