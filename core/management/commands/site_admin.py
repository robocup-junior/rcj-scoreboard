"""Grant, revoke or list site admins (superusers). Break-glass: see core/break_glass.py.

This replaces ``createsuperuser`` in ``docs/deploy.md``. Promoting a site admin stays a
server-console task on purpose: it needs access to the ``web`` container.
"""

from django.contrib.auth import get_user_model

from core.break_glass import BreakGlassCommand


class Command(BreakGlassCommand):
    help = "Grant, revoke or list site admins (superusers). Each action takes --dry-run."

    def add_actions(self):
        grant = self.add_action(
            "grant", "Make EMAIL a site admin; creates a passwordless account if needed."
        )
        grant.add_argument("email")
        revoke = self.add_action("revoke", "Take site admin away from EMAIL.")
        revoke.add_argument("email")
        self.add_action("list", "List the site admins.", dry_run=False)

    def do_grant(self, email):
        user = self.find_or_build_user(email)
        self.require_active(user)
        # is_staff too, as createsuperuser sets it; the admin site itself ignores it.
        flags = {"is_superuser": True, "is_staff": True}
        if self.save_new_user(user, **flags):
            return
        if not self.set_fields(user, f"account {user.email}", **flags):
            self.unchanged(f"{user.email} is already a site admin")

    def do_revoke(self, email):
        user = self.find_user(email)
        # is_staff goes too: a leftover flag would only confuse the next reader.
        if not self.set_fields(user, f"account {user.email}", is_superuser=False, is_staff=False):
            self.unchanged(f"{user.email} is not a site admin")
            return
        remaining = get_user_model().objects.filter(is_superuser=True, is_active=True)
        if not remaining.exclude(pk=user.pk).exists():
            self.stdout.write(
                self.style.WARNING(
                    "No active site admin is left. Grant one with `manage.py site_admin grant`."
                )
            )

    def do_list(self):
        admins = get_user_model().objects.filter(is_superuser=True).order_by("email")
        if not admins:
            self.stdout.write("No site admins.")
        for user in admins:
            state = "" if user.is_active else "  [deactivated: holds no rights]"
            name = user.get_full_name()
            self.stdout.write(f"{user.email}{f'  ({name})' if name else ''}{state}")
