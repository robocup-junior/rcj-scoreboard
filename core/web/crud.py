"""Generic bases for the create / edit / delete pages rendered by ``templates/crud/``."""

from functools import cached_property

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views.generic import TemplateView
from django.views.generic.edit import DeleteView, UpdateView

from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.concurrency import FORM_STALE, posted_token_matches
from core.seeded import ListError, SeededList


class FailedSaveStatusMixin:
    """``form_invalid`` re-renders with 400 so a failed save is not mistaken for success."""

    def form_invalid(self, form):
        response = super().form_invalid(form)
        response.status_code = getattr(form, "invalid_status", 400)
        return response


class FormPageMixin(FailedSaveStatusMixin):
    """Context for ``crud/form.html``: ``form_title``, ``submit_label``, ``cancel_url``.

    Subclasses set ``submit_label`` and implement ``get_form_title()`` (and
    ``get_cancel_url()`` when Cancel should not land on the success URL).
    """

    template_name = "crud/form.html"
    submit_label = "Save"

    def get_form_title(self) -> str:
        raise NotImplementedError

    def get_cancel_url(self) -> str:
        return self.get_success_url()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form_title"] = self.get_form_title()
        ctx["submit_label"] = self.submit_label
        ctx["cancel_url"] = self.get_cancel_url()
        ctx["page_crumb"] = ctx["form_title"]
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
            return self.value_taken(form)

    def value_taken(self, form):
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
    / ``submit_label`` for the page, and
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

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("delete_error", None)
        ctx.setdefault("confirm_heading", self.get_confirm_heading())
        ctx.setdefault("confirm_warning", self.get_confirm_warning())
        ctx.setdefault("submit_label", self.submit_label)
        ctx.setdefault("page_crumb", self.submit_label)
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


class RowMixin:
    """One row of the tournament, or of the whole site when the view sets ``tournament = None``.

    Subclasses set ``model``, ``noun`` (the row in the page's titles) and ``back``, the URL name of
    the page listing the rows. List the access gate first. Narrow ``get_queryset`` when the page
    is only for some rows; any other row is a 404.
    """

    model = None
    noun = ""
    back = ""

    def get_queryset(self):
        rows = super().get_queryset()
        return rows.filter(tournament=self.tournament) if self.tournament else rows

    def get_success_url(self) -> str:
        return self.url(self.back) if self.tournament else reverse(self.back)


class RowEditView(RowMixin, UniqueRaceMixin, FormPageMixin, UpdateView):
    """Add a row (no ``pk`` in the URL: ``self.object`` is ``None``) or edit one.

    The whole POST runs in one transaction, under the tournament lock. ``save_row`` is the hook
    for what is written with the row; a unique constraint it hits becomes a form error with
    nothing saved.
    """

    @property
    def submit_label(self) -> str:
        return "Save" if self.object else "Create"

    def get_form_title(self) -> str:
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"

    def saved_message(self, created: bool) -> str:
        return f"Saved {self.object}."

    def save_row(self, form) -> None:
        self.object = form.save()

    def get_object(self, queryset=None):
        return super().get_object(queryset) if "pk" in self.kwargs else None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.tournament:
            kwargs["tournament"] = self.tournament
        return kwargs

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        if self.tournament:
            self.tournament = lock_tournament(self.tournament.pk)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        created = self.object is None
        try:
            with transaction.atomic():
                self.save_row(form)
        except IntegrityError:
            return self.value_taken(form)
        messages.success(self.request, self.saved_message(created))
        return redirect(self.get_success_url())


class RowDeleteView(RowMixin, ConfirmDeleteView):
    """Delete a row, after the confirm page."""

    def get_confirm_heading(self) -> str:
        return f"Delete {self.noun} {self.object}?"

    def deleted_message(self) -> str:
        """The success message; empty for none."""
        return ""

    def form_valid(self, form):
        message = self.deleted_message()
        response = super().form_valid(form)
        if message:
            messages.success(self.request, message)
        return response


class EditableListView(TournamentLockedPostMixin, TemplateView):
    """The page of a ``SeededList``: a table with an input per row, and one to add a row.

    A POST saves the whole table or nothing. Someone else's save since the page was opened (409)
    or a ``ListError`` (400) shows the page again; ``rows`` puts in what ``request.POST`` typed.

    Subclasses set ``listing`` and implement ``rows()`` and ``save_rows(post)``, which returns
    the success message.
    """

    listing: SeededList

    def rows(self) -> list[dict]:
        raise NotImplementedError

    def save_rows(self, post) -> str:
        raise NotImplementedError

    def get_context_data(self, **kwargs):
        page = {
            "rows": self.rows(),
            "can_edit": not self.tournament.is_archived,
            "token": self.request.POST.get("token") or self.listing.token(self.tournament),
            "error": "",
            "stale": False,
        }
        return super().get_context_data(**{**page, **kwargs})

    def locked_post(self, request, *args, **kwargs):
        if not posted_token_matches(self.listing.token(self.tournament), request.POST):
            return self.render_to_response(
                self.get_context_data(error=FORM_STALE, stale=True), status=409
            )
        self.listing.ensure(self.tournament)  # a write: only this POST stores a missing seed
        try:
            with transaction.atomic():
                message = self.save_rows(request.POST)
        except ListError as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        messages.success(request, message)
        return redirect(request.path)


class MoveAndDeleteView(TournamentLockedPostMixin, TemplateView):
    """The red page that deletes a row of a ``SeededList``: an unused row goes at once, for one
    in use it asks which row its users move to. A row stored as ``built_in`` is a 404.

    Subclasses set ``listing``, ``back`` (the list page's URL name) and ``counted`` (the word for
    a user of the row, if the success message names it), and implement ``count()`` and
    ``delete_row(move_to)``, which gets the posted value and returns how many it moved.
    """

    listing: SeededList
    back = ""
    prefix = ""  # before the row's name in the success message
    counted = ""

    @cached_property
    def row(self):
        row = get_object_or_404(
            self.listing.model, pk=self.kwargs["pk"], tournament=self.tournament
        )
        if getattr(row, "built_in", False):
            raise Http404
        return row

    def count(self) -> int:
        raise NotImplementedError

    def others(self) -> list[tuple]:
        """The ``(value, name)`` choices of "Move them to"."""
        rows = self.listing.rows(self.tournament)
        return [(row.pk, str(row)) for row in rows if row.pk != self.row.pk]

    def delete_row(self, move_to: str) -> int:
        raise NotImplementedError

    def get_context_data(self, **kwargs):
        page = {
            "row": self.row,
            "count": self.count(),
            "others": self.others(),
            "cancel_url": self.url(self.back),
        }
        return super().get_context_data(**{**page, **kwargs})

    def locked_post(self, request, *args, **kwargs):
        move_to = request.POST.get("move_to", "")
        names = {str(value): name for value, name in self.others()}
        try:
            moved = self.delete_row(move_to)
        except ListError as exc:
            return self.render_to_response(self.get_context_data(delete_error=str(exc)), status=400)
        message = f"Deleted {self.prefix}{self.row}"
        if moved:
            users = f"{moved} {self.counted}{pluralize(moved)}" if self.counted else moved
            message += f"; moved {users} to {names.get(move_to, move_to)}"
        messages.success(request, f"{message}.")
        return redirect(self.url(self.back))
