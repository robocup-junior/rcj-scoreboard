"""Fields -> Field types: one list of the tournament's field types to rename, add and delete.
Anyone who sees the Fields page reads it; the people who manage fields change it."""

from django.contrib import messages
from django.shortcuts import redirect

from core.fields import types as field_types
from core.mixins import CapabilityRequiredMixin
from core.models import FieldType
from core.roles import Cap
from core.web.crud import EditableListView, MoveAndDeleteView


class FieldTypesView(CapabilityRequiredMixin, EditableListView):
    template_name = "field/types.html"
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    listing = field_types.TYPES

    def rows(self):
        """The built-in types first, by group (Soccer 1v1, Soccer 2v2, Other; Line, Maze), then
        the tournament's own, by group. "Other" has no stored row (``t`` is None)."""
        types = field_types.types_of(self.tournament)
        seed = [row.code for row in field_types.SEED]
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
            t.name = self.request.POST.get(f"name_{t.pk}", t.name)
        return rows + [{"t": t, "use": uses[t.group, t.code], "built_in": False} for t in own]

    def get_context_data(self, **kwargs):
        post = self.request.POST
        return super().get_context_data(
            new_name=post.get("new_name", ""),
            new_group=post.get("new_group", FieldType.Group.SOCCER),
            groups=FieldType.Group.choices,
            **kwargs,
        )

    def save_rows(self, post):
        changed = 0
        for row in field_types.types_of(self.tournament):
            if f"name_{row.pk}" in post and row.code not in field_types.BUILT_IN:
                changed += field_types.rename_type(row, post[f"name_{row.pk}"])
        if post.get("new_name", "").strip():
            group = post.get("new_group") or FieldType.Group.SOCCER
            field_types.add_type(self.tournament, post["new_name"], group)
            changed += 1
        return "Saved the field types." if changed else "Nothing changed."


class FieldTypeDeleteView(CapabilityRequiredMixin, MoveAndDeleteView):
    template_name = "field/type_delete.html"
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    listing = field_types.TYPES
    back = "tournament:field_types"
    prefix = "the field type "

    def get(self, request, *args, **kwargs):
        if self.row.code in field_types.BUILT_IN:  # its POST is refused too (delete_type)
            messages.error(request, f"{self.row.name} is built in and cannot be deleted.")
            return redirect(self.url(self.back))
        return super().get(request, *args, **kwargs)

    def count(self):
        return field_types.use_of(self.row).total

    def others(self):
        return field_types.move_targets(self.row)

    def get_context_data(self, **kwargs):
        return super().get_context_data(use=field_types.use_of(self.row), **kwargs)

    def delete_row(self, move_to):
        return field_types.delete_type(self.row, move_to=move_to)
