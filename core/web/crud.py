"""Generic bases for the create / edit / delete pages rendered by ``templates/crud/``."""

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.shortcuts import get_object_or_404
from django.views.generic.edit import DeleteView

from core.archive import lock_tournament


class FailedSaveStatusMixin:
    """``form_invalid`` re-renders with 400 so a failed save is not mistaken for success."""

    def form_invalid(self, form):
        response = super().form_invalid(form)
        response.status_code = 400
        return response


class FormPageMixin(FailedSaveStatusMixin):
    """Context for ``crud/form.html``: ``form_title``, ``submit_label``, ``cancel_url``.

    Subclasses set ``submit_label`` and implement ``get_form_title()`` (and
    ``get_cancel_url()`` when Cancel should not land on the success URL).
    Optional ``get_breadcrumbs()`` returns ``[(label, url_or_None), ...]``.
    """

    template_name = "crud/form.html"
    submit_label = "Save"

    def get_form_title(self) -> str:
        raise NotImplementedError

    def get_cancel_url(self) -> str:
        return self.get_success_url()

    def get_breadcrumbs(self) -> list:
        return []

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form_title"] = self.get_form_title()
        ctx["submit_label"] = self.submit_label
        ctx["cancel_url"] = self.get_cancel_url()
        ctx["breadcrumbs"] = self.get_breadcrumbs()
        return ctx


class UniqueRaceMixin:
    """Turn a concurrent-insert ``IntegrityError`` into a form error instead of a 500.

    ``ModelForm.validate_unique`` catches the common duplicate; two requests
    that both pass validation still race at the DB constraint.
    """

    integrity_error_field: str | None = None
    integrity_error_message = "This value is already taken. Try a different one."

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(self.integrity_error_field, self.integrity_error_message)
            return self.form_invalid(form)


class ConfirmDeleteView(DeleteView):
    """GET shows a warning page, POST deletes; blocked deletes re-render with ``delete_error``.

    HTTP DELETE is disabled because Django wires ``DeletionMixin.delete`` to
    dispatch independently of ``post``, which would bypass every check here.
    The delete runs in a transaction with the row locked so ``check_deletable``
    and the cascade see the same state; PROTECT / RESTRICT relations that
    block the cascade become a friendly refusal. A tournament-scoped view takes the
    tournament lock first (``core.archive.lock_tournament``), so an archive that
    committed after dispatch's check refuses the delete (#213).

    Hooks: ``confirm_field`` + ``get_confirm_value()`` for typed confirmation,
    ``check_deletable()`` returning a refusal message or ``None``, ``ask_first()``
    (under the same locks) to show the confirm page again instead of deleting,
    ``get_cancel_url()``, ``get_confirm_heading()`` / ``get_confirm_warning()``
    / ``submit_label`` / ``get_breadcrumbs()`` for the page, and
    ``on_protected()`` for the PROTECT / RESTRICT response.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "crud/confirm_delete.html"
    confirm_field: str | None = None
    submit_label = "Delete"
    protected_message = (
        "This item cannot be deleted because other records still reference it. "
        "Remove those first and try again."
    )

    def get_confirm_value(self) -> str:
        raise NotImplementedError

    def normalize_confirm(self, typed: str) -> str:
        return typed.strip()

    def check_deletable(self) -> str | None:
        return None

    def ask_first(self) -> bool:
        return False

    def get_cancel_url(self) -> str:
        return self.get_success_url()

    def get_confirm_heading(self) -> str:
        return f"Delete {self.object}?"

    def get_confirm_warning(self) -> str:
        return ""

    def get_breadcrumbs(self) -> list:
        return []

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("delete_error", None)
        ctx.setdefault("confirm_heading", self.get_confirm_heading())
        ctx.setdefault("confirm_warning", self.get_confirm_warning())
        ctx.setdefault("submit_label", self.submit_label)
        ctx.setdefault("breadcrumbs", self.get_breadcrumbs())
        ctx["cancel_url"] = self.get_cancel_url()
        ctx["confirm_field"] = self.confirm_field
        if self.confirm_field:
            ctx["confirm_value"] = self.get_confirm_value()
        return ctx

    def refuse(self, message: str):
        ctx = self.get_context_data(object=self.object)
        ctx["delete_error"] = message
        return self.render_to_response(ctx)

    def on_protected(self):
        return self.refuse(self.protected_message)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.confirm_field:
            typed = self.normalize_confirm(request.POST.get(self.confirm_field, ""))
            if typed != self.get_confirm_value():
                return self.refuse(f"Type '{self.get_confirm_value()}' exactly to confirm.")
        try:
            with transaction.atomic():
                if (tournament := getattr(self, "tournament", None)) is not None:
                    lock_tournament(tournament.pk)
                manager = type(self.object)._default_manager
                self.object = get_object_or_404(manager.select_for_update(), pk=self.object.pk)
                blocked = self.check_deletable()
                if blocked is None:
                    if self.ask_first():
                        return self.render_to_response(self.get_context_data(object=self.object))
                    return super().post(request, *args, **kwargs)
        except ProtectedError, RestrictedError:
            return self.on_protected()
        return self.refuse(blocked)
