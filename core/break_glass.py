"""Shared plumbing for the break-glass management commands (``docs/deploy.md``).

Production runs without Django admin, so the few account and tournament fixes that have no
page yet are management commands, run from the ``web`` container's console:
``site_admin``, ``region_admin``, ``user`` and ``tournament``. Each one

- is idempotent: asking for the state that is already there changes nothing;
- takes ``--dry-run``, which prints the same report and writes nothing;
- prints every change it makes, field by field;
- logs every write twice over: a structured ``core.break_glass`` log line (``via: "cli"``),
  and, for audited tournament rows, an Activity entry marked ``via: "cli"`` through
  ``core.audit.audit_context``.

Writes go through ``save()``/``delete()`` only, never ``update()`` or bulk calls, so every
auditlog signal sees them, including on models that become audited later.
"""

import inspect
import logging

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Model

from core.audit import audit_context
from core.regions import REGIONS

VIA_CLI = {"via": "cli"}

logger = logging.getLogger("core.break_glass")


def _show(value) -> str:
    return "(blank)" if value in ("", None) else str(value)


class BreakGlassCommand(BaseCommand):
    """A command made of subcommands (``grant``, ``revoke``...), each with ``--dry-run``.

    Subclasses build their subcommands with ``add_action`` in ``add_actions`` and handle
    each in a ``do_<action>`` method (``do_<action>_<sub_action>`` for a nested one made
    with ``add_sub_actions``; dashes become underscores). Everything one run writes happens
    in one transaction, inside ``audit_context(additional_data=VIA_CLI)``.
    """

    def add_arguments(self, parser):
        self._actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
        self.add_actions()

    def add_actions(self):
        raise NotImplementedError

    def add_action(self, name, help_text, *, under=None, dry_run=True):
        parser = (under or self._actions).add_parser(name, help=help_text, description=help_text)
        if dry_run:
            parser.add_argument(
                "--dry-run", action="store_true", help="Print what would change; write nothing."
            )
        return parser

    def add_sub_actions(self, name, help_text):
        parser = self._actions.add_parser(name, help=help_text, description=help_text)
        return parser.add_subparsers(dest="sub_action", metavar="ACTION", required=True)

    def handle(self, *args, action, sub_action=None, dry_run=False, **options):
        self.dry_run = dry_run
        self.changed = 0
        self._log_lines = []
        command = self.__module__.rsplit(".", 1)[-1]
        self.command = " ".join(part for part in (command, action, sub_action) if part)
        method = getattr(
            self, "_".join(p for p in ("do", action, sub_action) if p).replace("-", "_")
        )
        # Only the action's own arguments: options also holds --verbosity, --settings...
        wanted = inspect.signature(method).parameters
        with transaction.atomic(), audit_context(additional_data=VIA_CLI):
            method(**{key: value for key, value in options.items() if key in wanted})
        # Logged once the transaction has committed, so a failed run claims no change.
        for args, extra in self._log_lines:
            logger.info(*args, extra=extra)
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN: nothing written."))
        elif self.changed:
            self.stdout.write(self.style.SUCCESS(f"Done: {self.changed} change(s) written."))

    # -- lookups ------------------------------------------------------------------

    def find_user(self, email):
        user = get_user_model().objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError(f"No account with the email {email!r}.")
        return user

    def find_or_build_user(self, email):
        """The account for ``email``; an unsaved passwordless one if there is none yet.

        Login is by magic link, so a new account needs no password: it signs in with the
        emailed link, like an account a host adds on the staff page.
        """
        User = get_user_model()
        email = User.objects.normalize_email(email.strip())
        try:
            validate_email(email)
        except ValidationError:
            raise CommandError(f"{email!r} is not a valid email address.") from None
        user = User.objects.filter(email__iexact=email).first()
        if user is None:
            user = User(email=email)
            user.set_unusable_password()
        return user

    def save_new_user(self, user, **values) -> bool:
        """Insert ``user`` with ``values`` if ``find_or_build_user`` built it. False if it
        already existed (``values`` are then left alone)."""
        if user.pk is not None:
            return False
        label = f"account {user.email} (no password: signs in with an emailed link)"
        self.create(user, label, **values)
        return True

    def require_active(self, user):
        if user.pk is not None and not user.is_active:
            raise CommandError(
                f"{user.email} is deactivated, and a deactivated account holds no rights. "
                f"Run `manage.py user reactivate {user.email}` first."
            )

    def check_region(self, region):
        if region not in REGIONS:
            raise CommandError(
                f"Unknown region {region!r}. Regions (core/regions.py): {', '.join(REGIONS)}"
            )
        return region

    # -- writes -------------------------------------------------------------------

    def set_fields(self, obj: Model, label: str, **values) -> bool:
        """Set ``values`` on saved ``obj`` and save just those fields. False if none differ."""
        changes = {
            name: (getattr(obj, name), value)
            for name, value in values.items()
            if getattr(obj, name) != value
        }
        if not changes:
            return False
        self._report("update", label, changes)
        for name, (_old, new) in changes.items():
            setattr(obj, name, new)
        if not self.dry_run:
            obj.save(update_fields=list(changes))
        return True

    def create(self, obj: Model, label: str, **values) -> None:
        for name, value in values.items():
            setattr(obj, name, value)
        self._report("create", label, {name: (None, value) for name, value in values.items()})
        if not self.dry_run:
            obj.save()

    def delete(self, obj: Model, label: str) -> None:
        self._report("delete", label, {})
        if not self.dry_run:
            obj.delete()

    def unchanged(self, message: str) -> None:
        self.stdout.write(f"{message}; nothing changed.")

    def _report(self, operation: str, label: str, changes: dict) -> None:
        """Print the change (as "would" on a dry run) and, when it is real, log it."""
        self.changed += 1
        verb = {"create": "Create", "update": "Change", "delete": "Delete"}[operation]
        prefix = "Would " + verb.lower() if self.dry_run else verb
        self.stdout.write(f"{prefix} {label}")
        for name, (old, new) in changes.items():
            shown = _show(new) if operation == "create" else f"{_show(old)} -> {_show(new)}"
            self.stdout.write(f"  {name}: {shown}")
        if self.dry_run:
            return
        # The JSON log formatter writes the ``extra`` keys as fields; plain logs get the message.
        shown = {
            name: _show(new) if operation == "create" else [_show(old), _show(new)]
            for name, (old, new) in changes.items()
        }
        self._log_lines.append(
            (
                ("%s: %s %s%s", self.command, operation, label, f" {shown}" if shown else ""),
                {
                    **VIA_CLI,
                    "command": self.command,
                    "operation": operation,
                    "target": label,
                    "changes": shown,
                },
            )
        )
