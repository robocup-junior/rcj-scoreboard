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

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import FORM_STALE, posted_token_matches
from core.fields import types as field_types
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import FieldType
from core.roles import Cap


class _TypesAccess(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE


class FieldTypesView(TournamentLockedPostMixin, _TypesAccess, TemplateView):
    template_name = "field/types.html"

    def rows(self):
        """The built-in types first, by group (Soccer 1v1, Soccer 2v2, Other; Line, Maze), then
        the tournament's own, by group. "Other" has no stored row (``t`` is None)."""
        types = field_types.types_of(self.tournament)
        seed = [code for code, _n, _g in field_types.SEED]
        built = sorted(
            (t for t in types if t.code in field_types.BUILT_IN), key=lambda t: seed.index(t.code)
        )
        groups = [g for g, _label in FieldType.Group.choices]
        own = sorted(
            (t for t in types if t.code not in field_types.BUILT_IN),
            key=lambda t: (groups.index(t.group), t.order, t.name.casefold()),
        )
        uses = field_types.uses_of(self.tournament)
        other = {"t": None, "use": field_types.Use(0, 0), "built_in": True}
        rows = [{"t": t, "use": uses[t.group, t.code], "built_in": True} for t in built]
        soccer = sum(1 for r in rows if r["t"].group == field_types.SOCCER)
        rows.insert(soccer, other)
        for t in own:
            # A refused save keeps the names as typed.
            t.name = self.request.POST.get(f"name_{t.pk}", t.name)
        return rows + [{"t": t, "use": uses[t.group, t.code], "built_in": False} for t in own]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        post = self.request.POST
        ctx.update(
            rows=self.rows(),
            can_edit=not self.tournament.is_archived,
            token=post.get("token") or field_types.edit_token(self.tournament),
            error=kwargs.get("error", ""),
            stale=kwargs.get("stale", False),
            new_name=post.get("new_name", ""),
            new_group=post.get("new_group", FieldType.Group.SOCCER),
            groups=FieldType.Group.choices,
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        post = request.POST
        if not posted_token_matches(field_types.edit_token(self.tournament), post):
            return self.render_to_response(
                self.get_context_data(error=FORM_STALE, stale=True), status=409
            )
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
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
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
