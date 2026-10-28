"""Grant, revoke or list region admins. Break-glass: see core/break_glass.py.

Regions are the slugs in ``core/regions.py``.
"""

from core.break_glass import BreakGlassCommand
from core.models import RegionAdmin


def _label(row):
    return f"region admin {row.user.email} for {row.region}"


class Command(BreakGlassCommand):
    help = "Grant, revoke or list region admins. Write actions take --dry-run."

    def add_actions(self):
        grant = self.add_action(
            "grant",
            "Make EMAIL an admin of REGION; creates a passwordless account if needed.",
        )
        grant.add_argument("email")
        grant.add_argument("region", help="A region slug from core/regions.py, e.g. 'germany'.")
        revoke = self.add_action(
            "revoke", "Take REGION (or, with no REGION, every region) away from EMAIL."
        )
        revoke.add_argument("email")
        revoke.add_argument("region", nargs="?")
        listing = self.add_action(
            "list", "List region admins: all of them, EMAIL's, or REGION's.", dry_run=False
        )
        listing.add_argument("email", nargs="?")
        listing.add_argument("--region")

    def do_grant(self, email, region):
        region = self.check_region(region)
        user = self.find_or_build_user(email)
        self.require_active(user)
        self.save_new_user(user)
        if user.pk is not None and RegionAdmin.objects.filter(user=user, region=region).exists():
            self.unchanged(f"{user.email} is already a region admin for {region}")
            return
        row = RegionAdmin(user=user, region=region)
        self.create(row, _label(row))

    def do_revoke(self, email, region=None):
        user = self.find_user(email)
        rows = RegionAdmin.objects.filter(user=user).select_related("user").order_by("region")
        if region is not None:
            rows = rows.filter(region=self.check_region(region))
        if not rows:
            where = f"for {region}" if region else "for any region"
            self.unchanged(f"{user.email} is not a region admin {where}")
        for row in rows:
            self.delete(row, _label(row))

    def do_list(self, email=None, region=None):
        rows = RegionAdmin.objects.select_related("user").order_by("region", "user__email")
        if email:
            rows = rows.filter(user=self.find_user(email))
        if region:
            rows = rows.filter(region=self.check_region(region))
        if not rows:
            self.stdout.write("No region admins.")
        for row in rows:
            state = "" if row.user.is_active else "  [deactivated: holds no rights]"
            granted = row.granted_at.date().isoformat()
            self.stdout.write(f"{row.region:24} {row.user.email}  (since {granted}){state}")
