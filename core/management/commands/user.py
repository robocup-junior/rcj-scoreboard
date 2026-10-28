"""Show or fix one account. Break-glass: see core/break_glass.py."""

from django.contrib.auth import get_user_model
from django.core.management.base import CommandError

from core.break_glass import BreakGlassCommand
from core.models import RegionAdmin, StaffGrant, TournamentMembership


class Command(BreakGlassCommand):
    help = "Show, deactivate, reactivate or rename an account. Write actions take --dry-run."

    def add_actions(self):
        show = self.add_action(
            "show", "Show EMAIL's account and everything it holds.", dry_run=False
        )
        show.add_argument("email")
        deactivate = self.add_action(
            "deactivate", "Deactivate EMAIL: it can no longer sign in and holds no rights."
        )
        deactivate.add_argument("email")
        reactivate = self.add_action("reactivate", "Reactivate EMAIL's account.")
        reactivate.add_argument("email")
        set_email = self.add_action("set-email", "Change EMAIL's sign-in address to NEW_EMAIL.")
        set_email.add_argument("email")
        set_email.add_argument("new_email")
        set_name = self.add_action(
            "set-name", "Set EMAIL's first and last name (pass '' to clear one)."
        )
        set_name.add_argument("email")
        set_name.add_argument("first_name")
        set_name.add_argument("last_name")

    def do_show(self, email):
        user = self.find_user(email)
        last_login = user.last_login.isoformat(timespec="minutes") if user.last_login else "never"
        lines = [
            f"email:       {user.email}",
            f"name:        {user.get_full_name() or '(blank)'}",
            f"active:      {'yes' if user.is_active else 'NO (deactivated: holds no rights)'}",
            f"site admin:  {'yes' if user.is_superuser else 'no'}",
            f"joined:      {user.date_joined.isoformat(timespec='minutes')}",
            f"last login:  {last_login}",
        ]
        regions = RegionAdmin.objects.filter(user=user).order_by("region")
        lines.append(f"region admin: {', '.join(r.region for r in regions) or '-'}")
        hosts = TournamentMembership.objects.filter(user=user).select_related("tournament")
        lines.append("host of:     " + (", ".join(sorted(m.tournament.slug for m in hosts)) or "-"))
        grants = StaffGrant.objects.filter(user=user).select_related("tournament")
        roles = sorted(f"{g.tournament.slug}: {g.role}" for g in grants)
        lines.append(f"staff roles: {'; '.join(roles) or '-'}")
        self.stdout.write("\n".join(lines))

    def _set(self, email, unchanged, **values):
        user = self.find_user(email)
        if not self.set_fields(user, f"account {user.email}", **values):
            self.unchanged(unchanged.format(email=user.email))

    def do_deactivate(self, email):
        self._set(email, "{email} is already deactivated", is_active=False)

    def do_reactivate(self, email):
        self._set(email, "{email} is already active", is_active=True)

    def do_set_email(self, email, new_email):
        target = self.find_or_build_user(new_email)
        old = get_user_model().objects.filter(email__iexact=email.strip()).first()
        if old is None and target.pk is not None:
            # Run again after it worked: the account already has the new address.
            self.unchanged(f"{target.email} already signs in with that address")
            return
        user = self.find_user(email)
        if target.pk == user.pk:
            if not self.set_fields(user, f"account {user.email}", email=target.email):
                self.unchanged(f"{user.email} already signs in with that address")
            return
        if target.pk is not None:
            raise CommandError(
                f"{target.email} already has its own account. Deactivate one of the two, "
                "or move the roles by hand; accounts are not merged."
            )
        self.set_fields(user, f"account {user.email}", email=target.email)

    def do_set_name(self, email, first_name, last_name):
        self._set(
            email,
            "{email} already has that name",
            first_name=first_name.strip(),
            last_name=last_name.strip(),
        )
