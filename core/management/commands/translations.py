"""Keeps the translation files under ``locale/`` in step with the source.

* ``update``: collect the marked texts into the ``.po`` files. Texts whose English changed keep
  their old translation as a proposal ("fuzzy"), with the earlier English beside it.
* ``check``: list what is missing, outdated or not marked for translation.
* ``apply FILE``: take over the reviewed translations somebody downloaded from the page that
  ``scripts/translation_page`` creates. ``--branch NAME`` commits them on a new branch.
* ``compile``: write the ``.mo`` files Django reads (part of the Docker build).
"""

import json
import subprocess
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.i18n import catalogs, scan


class Command(BaseCommand):
    help = "Update, check, review or compile the translation files."
    requires_system_checks = ()

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["update", "check", "apply", "compile"])
        parser.add_argument("file", nargs="?", type=Path, help="apply: the downloaded file")
        parser.add_argument("--branch", help="apply: commit the reviewed texts on this new branch")

    def handle(self, *, action, file, branch, **options):
        if action == "apply":
            if file is None:
                raise CommandError("Name the file that was downloaded from the page.")
            self.apply(file, branch)
            return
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

    def apply(self, file, branch):
        try:
            reviewed = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CommandError(f"{file} cannot be read: {error}") from error
        if branch:
            self.git("switch", "--create", branch)
        taken, refused = catalogs.apply(reviewed)
        for line in refused:
            self.stderr.write(line)
        self.stdout.write(f"{taken} reviewed texts taken over, {len(refused)} refused.")
        if branch and taken:
            self.git("commit", "--quiet", "-m", "i18n: reviewed translations", "--", "locale")

    def git(self, *command):
        done = subprocess.run(
            ["git", *command],
            cwd=settings.BASE_DIR,
            check=False,
            capture_output=True,
            text=True,
        )
        if done.returncode:
            raise CommandError(done.stderr.strip() or done.stdout.strip())
