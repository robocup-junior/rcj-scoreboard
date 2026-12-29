"""Shared CSV import views and diff-description helpers for teams, people, and referees."""

from __future__ import annotations

import csv
import io
import logging

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext_lazy, pgettext
from django.views import View
from django.views.generic.edit import FormView

from core.web.crud import FormPageMixin

logger = logging.getLogger(__name__)


def _row_attr(row, name):
    return row[name] if isinstance(row, dict) else getattr(row, name)


def _format_cell(value) -> str:
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    return str(value) if value not in (None, "") else pgettext("value of a field", "empty")


#: What ``describe_field_updates`` says is replaced, by its noun: some records, or none.
_REPLACED = {
    "team": (
        ngettext_lazy(
            "%(count)s existing team: %(names)s", "%(count)s existing teams: %(names)s", "count"
        ),
        gettext_lazy("nothing: every row is a new team"),
    ),
    "volunteer": (
        ngettext_lazy(
            "%(count)s existing volunteer: %(names)s",
            "%(count)s existing volunteers: %(names)s",
            "count",
        ),
        gettext_lazy("nothing: every row is a new volunteer"),
    ),
}


def describe_field_updates(
    rows,
    instances: dict,
    diff_fields: tuple[tuple[str, str], ...],
    *,
    noun: str,
    name_fn,
    unchanged_label: str,
    by_fn,
    extra_changes=None,
    set_change_note: bool = False,
    max_named: int = 8,
) -> dict:
    """Summarize what confirming an import overwrites on existing records, in plain words;
    ``noun`` is a key of ``_REPLACED``."""
    notes = []
    for row in rows:
        if _row_attr(row, "action") != "update":
            continue
        obj = instances.get(_row_attr(row, "existing_pk"))
        if obj is None:
            continue
        data = _row_attr(row, "data")
        changes = []
        for field_name, label in diff_fields:
            new = data.get(field_name)
            if new in (None, "", [], ()):
                continue
            old = getattr(obj, field_name, None)
            if _format_cell(old) != _format_cell(new):
                changes.append(
                    _("%(field)s %(old)s to %(new)s")
                    % {"field": label, "old": _format_cell(old), "new": _format_cell(new)}
                )
        if extra_changes is not None:
            changes.extend(extra_changes(obj, data))
        summary = "; ".join(changes) if changes else unchanged_label
        if set_change_note and not isinstance(row, dict):
            row.change_note = summary
        notes.append(f"{name_fn(obj)} ({summary})")

    created = sum(1 for r in rows if _row_attr(r, "action") == "create")
    some, none = _REPLACED[noun]
    if notes:
        names = ", ".join(notes[:max_named])
        more = len(notes) - max_named
        if more > 0:
            names = _("%(names)s, and %(count)s more") % {"names": names, "count": more}
        replaces = some % {"count": len(notes), "names": names}
    else:
        replaces = none
    return {"replaces": replaces, "by": by_fn(created)}


class CsvTemplateDownloadView(View):
    """Downloadable CSV template view with optional UTF-8 BOM for Excel."""

    http_method_names = ["get", "head", "options"]
    content_type = "text/csv; charset=utf-8"
    include_bom = False
    columns: tuple[str, ...] = ()

    def get_filename(self) -> str:
        raise NotImplementedError

    def get_rows(self):
        return ()

    def get_csv_body(self) -> str:
        out = io.StringIO()
        if self.include_bom:
            out.write("\ufeff")
        rows = self.get_rows()
        if rows and isinstance(rows[0], dict):
            writer = csv.DictWriter(out, self.columns, restval="")
            writer.writeheader()
            writer.writerows(rows)
        else:
            writer = csv.writer(out)
            writer.writerow(self.columns)
            writer.writerows(rows)
        return out.getvalue()

    def get(self, request, *args, **kwargs):
        response = HttpResponse(self.get_csv_body(), content_type=self.content_type)
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=self.get_filename()
        )
        return response


class CsvImportUploadView(FormPageMixin, FormView):
    """Shared upload -> parse -> preview/stash flow for bulk CSV/JSON imports."""

    file_field_name = "csv_file"
    preview_template_name = ""
    file_error_status = 400
    clear_stash_on_upload = False

    def session_key(self) -> str:
        raise NotImplementedError

    def parse_upload(self, uploaded_file):
        raise NotImplementedError

    def prepare_preview(self, parsed) -> tuple[dict, dict | None]:
        raise NotImplementedError

    def form_valid(self, form):
        if self.clear_stash_on_upload:
            self.request.session.pop(self.session_key(), None)
        parsed = self.parse_upload(form.cleaned_data[self.file_field_name])
        if parsed.file_errors:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=parsed.file_errors),
                status=self.file_error_status,
            )
        context, stash = self.prepare_preview(parsed)
        if stash is not None:
            self.request.session[self.session_key()] = stash
        return render(self.request, self.preview_template_name, context)


class CsvImportConfirmView(View):
    """Shared logging, flash-on-failure, and redirect helpers for CSV import confirms."""

    http_method_names = ["post", "options"]
    log_prefix = ""
    import_url_name = ""
    done_url_name = ""

    def log_scope_extra(self) -> dict:
        return {"tournament_id": self.tournament.pk}

    def log_success(self, summary: dict, **extra) -> None:
        logger.info(
            f"{self.log_prefix}_confirm_success",
            extra={
                **self.log_scope_extra(),
                "actor_email": self.request.user.email,
                "create_count": summary["create"],
                "update_count": summary["update"],
                **extra,
            },
        )

    def fail(self, message: str):
        logger.warning(
            f"{self.log_prefix}_confirm_failed",
            extra={**self.log_scope_extra(), "actor_email": self.request.user.email},
        )
        messages.error(self.request, message)
        return redirect(self.url(self.import_url_name))
