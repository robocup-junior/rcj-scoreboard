"""Fields -> Field types (LF-01): editable list and reassign-on-delete confirmation."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.generic import TemplateView

from core.fields import types as field_types
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import FieldType
from core.roles import Cap
from core.web.crud import ReassignDeleteView


class _TypesAccess(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE


class FieldTypesView(TournamentLockedPostMixin, _TypesAccess, TemplateView):
    template_name = "field/types.html"

    def rows(self):
        types = field_types.types_of(self.tournament)
        usage = field_types.usage_by_row(self.tournament)
        empty = field_types.Use(0, 0)
        seed = [code for code, _n, _g in field_types.SEED]
        built = sorted(
            (t for t in types if t.code in field_types.BUILT_IN), key=lambda t: seed.index(t.code)
        )
        groups = [g for g, _label in FieldType.Group.choices]
        own = sorted(
            (t for t in types if t.code not in field_types.BUILT_IN),
            key=lambda t: (groups.index(t.group), t.order, t.name.casefold()),
        )
        rows = [
            {
                "t": t,
                "use": usage.get((t.group, t.code), empty) if t.pk else empty,
                "built_in": True,
            }
            for t in built
        ]
        soccer = sum(1 for r in rows if r["t"].group == field_types.SOCCER)
        rows.insert(soccer, {"t": None, "use": empty, "built_in": True})
        return rows + [
            {"t": t, "use": usage.get((t.group, t.code), empty), "built_in": False} for t in own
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

    def locked_post(self, request, *args, **kwargs):
        post = request.POST
        field_types.ensure(self.tournament)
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
        messages.success(request, _("Saved the field types.") if changed else _("Nothing changed."))
        return redirect("tournament:field_types", slug=self.tournament.slug)


class FieldTypeDeleteView(_TypesAccess, ReassignDeleteView):
    page_title = gettext_lazy("Field types")
    tournament_heading = gettext_lazy("Field types")
    list_url_name = "tournament:field_types"
    error_cls = field_types.FieldTypeError

    def get_item(self):
        return get_object_or_404(FieldType, pk=self.kwargs["pk"], tournament=self.tournament)

    def get(self, request, *args, **kwargs):
        row = self.get_item()
        if row.code in field_types.BUILT_IN:
            text = _("%(name)s is built in and cannot be deleted.") % {"name": row.name}
            messages.error(request, text)
            return redirect("tournament:field_types", slug=self.tournament.slug)
        return super().get(request, *args, **kwargs)

    def confirm_context(self, item):
        use = field_types.use_of(item)
        lead = (
            format_html(
                ngettext(
                    "<strong>{use}</strong> use this type. Choose where it goes: they are changed "
                    "to that type, nothing else about them changes.",
                    "<strong>{use}</strong> use this type. Choose where they go: they are changed "
                    "to that type, nothing else about them changes.",
                    use.total,
                ),
                use=use.sentence(),
            )
            if use
            else _("No field or league uses this type.")
        )
        warning = (
            _(
                "The type goes for good. Fields and leagues that used it move to the type you "
                "choose (they are listed in the activity log)."
            )
            if use
            else _(
                "The type goes for good. Fields and leagues that used it move to the type you "
                "choose."
            )
        )
        return {
            "confirm_heading": _("Delete the field type %(name)s") % {"name": item.name},
            "lead_html": lead,
            "warning_text": warning,
            "in_use": bool(use),
            "move_choices": field_types.move_targets(item),
        }

    def perform_delete(self, item, move_to):
        moved = field_types.delete_type(item, move_to=move_to)
        dest = dict(field_types.label_map(self.tournament)).get(move_to, move_to)
        text = (
            _("Deleted the field type %(name)s; moved %(count)s to %(target)s.")
            if moved
            else _("Deleted the field type %(name)s.")
        )
        return moved, text % {"name": item.name, "count": moved, "target": dest}
