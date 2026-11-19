"""Fields -> Field types (LF-01): one list of the tournament's field types to rename, add and
delete, laid out like the Calendar item categories page (AUD-2). Anyone who sees the Fields page
reads it; the people who manage fields change it. The built-in types (Soccer 1v1, Soccer 2v2, Line,
Maze: ``field_types.BUILT_IN``) keep their name and are never deleted. A type in use is deleted
only through the red confirmation, which says how many fields and leagues use it and where they
go."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from core import field_types
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import FieldType
from core.roles import Cap


class _TypesAccess(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE


class FieldTypesView(_TypesAccess, TemplateView):
    template_name = "field/types.html"

    def rows(self):
        return [
            {
                "t": t,
                "use": field_types.use_of(t) if t.pk else field_types.Use(0, 0),
                "built_in": t.code in field_types.BUILT_IN,
            }
            for t in field_types.types_of(self.tournament)
        ]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            rows=self.rows(),
            can_edit=not self.tournament.is_archived,
            error=kwargs.get("error", ""),
            new_name=kwargs.get("new_name", ""),
            new_group=kwargs.get("new_group", FieldType.Group.SOCCER),
            groups=FieldType.Group.choices,
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        post = request.POST
        field_types.ensure(self.tournament)  # a write: only this POST stores a missing seed
        changed = 0
        try:
            with transaction.atomic():
                for row in FieldType.objects.filter(tournament=self.tournament):
                    if f"name_{row.pk}" in post and row.code not in field_types.BUILT_IN:
                        changed += field_types.rename_type(row, post[f"name_{row.pk}"])
                if post.get("new_name", "").strip():
                    field_types.add_type(
                        self.tournament,
                        post["new_name"],
                        post.get("new_group") or FieldType.Group.SOCCER,
                    )
                    changed += 1
        except field_types.FieldTypeError as exc:
            return self.render_to_response(
                self.get_context_data(
                    error=str(exc),
                    new_name=post.get("new_name", ""),
                    new_group=post.get("new_group", FieldType.Group.SOCCER),
                ),
                status=400,
            )
        messages.success(request, "Saved the field types." if changed else "Nothing changed.")
        return redirect("tournament:field_types", slug=self.tournament.slug)


class FieldTypeDeleteView(_TypesAccess, TemplateView):
    """The red confirmation: an unused type goes at once; one in use asks where its fields and
    leagues go."""

    template_name = "field/type_delete.html"

    def get_object(self):
        return get_object_or_404(FieldType, pk=self.kwargs["pk"], tournament=self.tournament)

    def get(self, request, *args, **kwargs):
        row = self.get_object()
        if row.code in field_types.BUILT_IN:  # its POST is refused too (delete_type)
            messages.error(request, f"{row.name} is built in and cannot be deleted.")
            return redirect("tournament:field_types", slug=self.tournament.slug)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        row = self.get_object()
        ctx.update(
            type=row,
            use=field_types.use_of(row),
            others=field_types.move_targets(row),
            error=kwargs.get("error", ""),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        row = self.get_object()
        move_to = request.POST.get("move_to") or None
        try:
            moved = field_types.delete_type(row, move_to=move_to)
        except field_types.FieldTypeError as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        messages.success(
            request,
            f"Deleted the field type {row.name}"
            + (
                f"; moved {moved} to {dict(field_types.label_map(self.tournament)).get(move_to, move_to)}."
                if moved
                else "."
            ),
        )
        return redirect("tournament:field_types", slug=self.tournament.slug)
