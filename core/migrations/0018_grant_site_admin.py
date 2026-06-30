"""Grant site-admin (superuser) rights to the maintainer's account.

Bootstraps an admin so the maintainer can sign in with full rights once this
is deployed. v1 has no passwords (login is the passwordless magic link), so the
account is created with an unusable password and authenticates via that flow;
a Django-admin password can be set later with `manage.py changepassword`.

Idempotent: promotes the existing user if one already has this email
(case-insensitive), otherwise creates it. The reverse demotes the account
(without deleting it). This runs in EVERY environment the migration is applied
to — including production — so the grant is intentional and visible here in the
migration history rather than done by hand.
"""

from django.contrib.auth.hashers import make_password
from django.db import migrations

ADMIN_EMAIL = "fabian.weller@f-wllr.de"


def grant_site_admin(apps, schema_editor):
    User = apps.get_model("core", "User")
    user = User.objects.filter(email__iexact=ADMIN_EMAIL).first()
    if user is None:
        # Unusable password: there is no password login in v1; the account
        # signs in via the magic-link flow.
        user = User(email=ADMIN_EMAIL, password=make_password(None))
    user.is_staff = True
    user.is_superuser = True
    user.save()


def revoke_site_admin(apps, schema_editor):
    User = apps.get_model("core", "User")
    user = User.objects.filter(email__iexact=ADMIN_EMAIL).first()
    if user is not None:
        user.is_staff = False
        user.is_superuser = False
        user.save()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0017_league_bye_home_goals_league_points_draw_and_more"),
    ]

    operations = [
        migrations.RunPython(grant_site_admin, revoke_site_admin),
    ]
