"""The import pages: download a template, upload a file and see what it would do, then confirm.

Each kind of file is an ``ImportSource`` mixed into the three views here, after the mixins that
gate the page (``core/views/team_import.py`` and its neighbours). The parsed rows wait in the
session between the preview and the confirm.
"""

import logging
import uuid
from dataclasses import asdict

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic.edit import FormView

from core.importing import ImportRefused, ImportWriter, ParsedImport, ParsedRow, Unconfirmed
from core.web.crud import FormPageMixin
from core.web.responses import attachment

logger = logging.getLogger(__name__)


class ImportSource:
    """One kind of import file.

    ``area`` names its routes (``tournament:<area>_import``, ``..._template``, ``..._confirm``),
    its templates (``<area>/import_upload.html``, ``<area>/import_preview.html``) and its session
    key.
    """

    area: str
    #: Where Cancel and a finished import lead.
    list_route: str
    template_type = "text/csv; charset=utf-8"

    # -- what a source supplies --

    def template_file(self) -> tuple[str, str]:
        """The name and the text of the file to start from."""
        raise NotImplementedError

    def parse(self, upload) -> ParsedImport:
        """``ValidationError`` when the file cannot be read at all."""
        raise NotImplementedError

    def preview(self, parsed: ParsedImport) -> dict:
        """The preview's own context, JSON-safe: it is stored with the rows."""
        raise NotImplementedError

    def check_ticks(self, stash: dict) -> None:
        """Raise ``Unconfirmed`` while a box of the preview still has to be ticked."""

    def writer(self, stash: dict) -> ImportWriter:
        raise NotImplementedError

    def committed(self, writer: ImportWriter) -> None:
        """What follows a finished import, e.g. mails."""

    # -- what the views share --

    @property
    def owner(self):
        """What the file is imported into; one preview per owner waits in the session."""
        return self.tournament

    @property
    def session_key(self) -> str:
        return f"{self.area}_import:{self.owner.pk}"

    def render_preview(self, stash: dict, *, status=200, **context):
        summary = stash["summary"]
        return render(
            self.request,
            f"{self.area}/import_preview.html",
            {
                **self.scope_context(),
                "rows": [ParsedRow(**row) for row in stash["rows"]],
                "summary": summary,
                "has_errors": summary["error"] > 0,
                "importable": summary["create"] + summary["update"],
                "preview_id": stash["preview_id"],
                "upload_url": self.url(f"tournament:{self.area}_import"),
                "confirm_url": self.url(f"tournament:{self.area}_import_confirm"),
                "list_url": self.url(self.list_route),
                **stash["context"],
                **context,
            },
            status=status,
        )


class ImportTemplateView(View):
    def get(self, request, *args, **kwargs):
        filename, text = self.template_file()
        return attachment(text, self.template_type, filename)


class ImportUploadView(FormPageMixin, FormView):
    """A file that cannot be read shows the upload form again; any other shows the preview, which
    can be confirmed when no row has an error and there is something to import."""

    submit_label = "Upload and preview"

    def get_template_names(self):
        return [f"{self.area}/import_upload.html"]

    def get_cancel_url(self):
        return self.url(self.list_route)

    def form_valid(self, form):
        # A preview must never outlive a newer, failing upload: its Confirm button would import
        # the old file.
        self.request.session.pop(self.session_key, None)
        (upload,) = form.cleaned_data.values()
        try:
            parsed = self.parse(upload)
        except ValidationError as exc:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=exc.messages), status=400
            )
        context = self.preview(parsed)
        stash = {
            "preview_id": uuid.uuid4().hex,
            "rows": [asdict(row) for row in parsed.rows],
            "summary": parsed.summary,
            "columns": sorted(parsed.columns),
            "context": context,
        }
        if not parsed.summary["error"] and parsed.summary["create"] + parsed.summary["update"]:
            self.request.session[self.session_key] = stash
        return self.render_preview(stash, file_warnings=parsed.file_warnings)


class ImportConfirmView(View):
    """Writes the rows of the preview the host saw, all or none."""

    def post(self, request, *args, **kwargs):
        stash = request.session.get(self.session_key)
        if not stash:
            return self.expired()
        if request.POST.get("preview_id") != stash["preview_id"]:
            # Another tab uploaded a newer file; its stash stays, so that preview still works.
            return self.stale(stash)
        writer = self.writer(stash)
        try:
            self.check_ticks(stash)
            # Any outcome but a question to the host uses the preview up.
            request.session.pop(self.session_key)
            writer.write(
                [ParsedRow(**row) for row in stash["rows"] if row["action"] in ("create", "update")]
            )
        except Unconfirmed as exc:
            request.session[self.session_key] = stash
            counted = {**stash, "summary": {**stash["summary"], **exc.counts}}
            return self.ask(counted, str(exc))
        except ImportRefused as exc:
            return self.fail(str(exc))
        self.committed(writer)
        summary = stash["summary"]
        logger.info(
            "%s_import_confirm_success",
            self.area,
            extra={
                **self.log_context(),
                "create_count": summary["create"],
                "update_count": summary["update"],
            },
        )
        messages.success(request, f"Import complete: {writer.outcome(summary)}.")
        return redirect(self.url(self.list_route))

    def expired(self):
        return self.fail("Import session expired; please re-upload your CSV.")

    def stale(self, stash):
        return self.fail(
            "This preview is out of date because a newer file was uploaded. "
            "Confirm the latest preview instead."
        )

    def ask(self, stash, question: str, **context):
        """The preview again, asking for the missing tick."""
        return self.render_preview(stash, confirm_error=question, **context)

    def fail(self, message: str):
        logger.warning("%s_import_confirm_failed", self.area, extra=self.log_context())
        messages.error(self.request, message)
        return redirect(self.url(f"tournament:{self.area}_import"))

    def log_context(self) -> dict:
        return {
            f"{self.owner._meta.model_name}_id": self.owner.pk,
            "actor_email": self.request.user.email,
        }
