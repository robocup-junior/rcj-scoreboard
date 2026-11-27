"""Teams -> Contact kinds (TP-12 b): the kinds of team contact as an editable list.

The Event categories page pattern: one table, a row to add, a red confirmation page for a delete
that moves the contacts of the kind to another one. Hosts edit; the built-in Member and Mentor
can be renamed but not deleted.
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import ContactKind
from core.roles import Cap
from core.teams import contact_kinds as kinds


class ContactKindsView(CapabilityRequiredMixin, TemplateView):
    template_name = "team/contact_kinds.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = kwargs.get("rows") or [
            {"kind": k, "count": kinds.in_use(k) if k.pk else 0}
            for k in kinds.kinds_of(self.tournament)
        ]
        ctx.update(
            rows=rows,
            can_edit=not self.tournament.is_archived,
            error=kwargs.get("error", ""),
            new_name=kwargs.get("new_name", ""),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        post = request.POST
        kinds.ensure(self.tournament)  # a write: only this POST stores a missing seed
        try:
            with transaction.atomic():
                for kind in kinds.kinds_of(self.tournament):
                    if f"name_{kind.pk}" in post:
                        kinds.rename_kind(kind, post[f"name_{kind.pk}"])
                if post.get("new_name", "").strip():
                    kinds.add_kind(self.tournament, post["new_name"])
        except kinds.KindError as exc:
            return self.render_to_response(
                self.get_context_data(error=str(exc), new_name=post.get("new_name", "")),
                status=400,
            )
        messages.success(request, "Saved the contact kinds.")
        return redirect(self.url("tournament:contact_kinds"))


class ContactKindDeleteView(CapabilityRequiredMixin, TemplateView):
    """The red confirmation: an unused kind goes at once; with contacts it asks where they go."""

    template_name = "team/contact_kind_delete.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_kind(self):
        return get_object_or_404(
            ContactKind, pk=self.kwargs["pk"], tournament=self.tournament, built_in=False
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        kind = self.get_kind()
        ctx.update(
            kind=kind,
            count=kinds.in_use(kind),
            others=[k for k in kinds.kinds_of(self.tournament) if k.pk != kind.pk],
            error=kwargs.get("error", ""),
            cancel_url=self.url("tournament:contact_kinds"),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        kind = self.get_kind()
        move_to = None
        if request.POST.get("move_to"):
            move_to = self.tournament.contact_kinds.filter(pk=request.POST["move_to"]).first()
        try:
            moved = kinds.delete_kind(kind, move_to=move_to)
        except kinds.KindError as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        messages.success(
            request,
            f"Deleted {kind.name}"
            + (
                f"; moved {moved} contact{'s' if moved != 1 else ''} to {move_to.name}."
                if moved
                else "."
            ),
        )
        return redirect(self.url("tournament:contact_kinds"))
