"""Keeps the translation files under ``locale/`` in step with the source.

* ``update``: collect the marked texts into the ``.po`` files. Texts whose English changed keep
  their old translation as a proposal ("fuzzy"), with the earlier English beside it.
* ``check``: list what is missing, outdated or not marked for translation.
* ``compile``: write the ``.mo`` files Django reads (part of the Docker build).
"""

from django.core.management.base import BaseCommand, CommandError

from core.i18n import catalogs, scan


class Command(BaseCommand):
    help = "Update, check or compile the translation files."
    requires_system_checks = ()

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["update", "check", "compile"])

    def handle(self, *, action, **options):
        try:
            if action == "compile":
                catalogs.compile_all()
            elif action == "update":
                still_open = catalogs.update()
                self.stdout.write(f"{still_open} texts still to translate in locale/.")
            else:
                found = scan.unmarked() + catalogs.check()
                if found:
                    raise CommandError("\n".join(found))
                self.stdout.write("Every text is marked and translated.")
        except catalogs.NotLiteral as error:
            raise CommandError(str(error)) from error
