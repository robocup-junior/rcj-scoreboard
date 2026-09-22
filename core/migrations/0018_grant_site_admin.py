"""Intentionally empty.

This migration used to grant site-admin (superuser) rights to one hardcoded
account in every environment it ran in. That grant has been removed: admins
are bootstrapped per environment with `manage.py createsuperuser` instead.

The migration is kept as a no-op (rather than deleted) because databases that
already applied it record it in `django_migrations`, and `0019` depends on it.
Accounts it already promoted are left unchanged.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0017_league_bye_home_goals_league_points_draw_and_more"),
    ]

    operations = []
