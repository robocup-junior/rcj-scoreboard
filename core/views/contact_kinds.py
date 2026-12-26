"""Teams -> Contact kinds (TP-12 b): editable list and reassign-on-delete confirmation."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils.html import format_html
from django.views.generic import TemplateView

from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import ContactKind
from core.roles import Cap
from core.teams import contact_kinds as kinds
from core.web.crud import ReassignDeleteView


class ContactKindsView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    template_name = "team/contact_kinds.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        counts = kinds.usage_counts(self.tournament)
        rows = kwargs.get("rows") or [
            {"kind": k, "count": counts.get(k.key, 0) if k.pk else 0}
            for k in kinds.kinds_of(self.tournament)
        ]
        ctx.update(
            rows=rows,
            can_edit=not self.tournament.is_archived,
            error=kwargs.get("error", ""),
            new_name=kwargs.get("new_name", ""),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        post = request.POST
        kinds.ensure(self.tournament)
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


class ContactKindDeleteView(CapabilityRequiredMixin, ReassignDeleteView):
    required_caps = Cap.TOURNAMENT_SETTINGS
    page_title = "Contact Kinds"
    tournament_heading = "Contact kinds"
    list_url_name = "tournament:contact_kinds"
    error_cls = kinds.KindError

    def get_item(self):
        return get_object_or_404(
            ContactKind, pk=self.kwargs["pk"], tournament=self.tournament, built_in=False
        )

    def confirm_context(self, item):
        count = kinds.in_use(item)
        others = [k for k in kinds.kinds_of(self.tournament) if k.pk != item.pk]
        lead = (
            format_html(
                "<strong>{} contact{}</strong> on teams {} of this kind. Move {} to another kind first.",
                count,
                "" if count == 1 else "s",
                "is" if count == 1 else "are",
                "it" if count == 1 else "them",
            )
            if count
            else "No contact is of this kind."
        )
        warning = (
            "The kind goes for good. A message or calendar item that was set to reach only this kind "
            "no longer reaches anyone through it"
            + ("; the moved contacts are reached as the kind they move to." if count else ".")
        )
        return {
            "confirm_heading": f"Delete the contact kind {item.name}",
            "lead_html": lead,
            "warning_text": warning,
            "in_use": bool(count),
            "move_choices": [(k.pk, k.name) for k in others],
        }

    def resolve_target(self, raw_value: str):
        pk = parse_pk(raw_value)
        return self.tournament.contact_kinds.filter(pk=pk).first() if pk is not None else None

    def perform_delete(self, item, move_to):
        moved = kinds.delete_kind(item, move_to=move_to)
        suffix = (
            f"; moved {moved} contact{'s' if moved != 1 else ''} to {move_to.name}."
            if moved
            else "."
        )
        return moved, f"Deleted {item.name}{suffix}"
