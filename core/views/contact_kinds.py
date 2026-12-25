"""Teams -> Contact kinds: the kinds of team contact as an editable list."""

from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.teams import contact_kinds as kinds
from core.web.crud import EditableListView, MoveAndDeleteView


class ContactKindsView(CapabilityRequiredMixin, EditableListView):
    template_name = "team/contact_kinds.html"
    required_caps = Cap.TOURNAMENT_SETTINGS
    listing = kinds.KINDS

    def rows(self):
        counts = kinds.use_counts(self.tournament)
        rows = []
        for kind in kinds.kinds_of(self.tournament):
            kind.name = self.request.POST.get(f"name_{kind.pk}", kind.name)
            rows.append({"kind": kind, "count": counts.get(kind.key, 0)})
        return rows

    def get_context_data(self, **kwargs):
        new_name = self.request.POST.get("new_name", "")
        return super().get_context_data(new_name=new_name, **kwargs)

    def save_rows(self, post):
        for kind in kinds.kinds_of(self.tournament):
            if f"name_{kind.pk}" in post:
                kinds.rename_kind(kind, post[f"name_{kind.pk}"])
        if post.get("new_name", "").strip():
            kinds.add_kind(self.tournament, post["new_name"])
        return "Saved the contact kinds."


class ContactKindDeleteView(CapabilityRequiredMixin, MoveAndDeleteView):
    template_name = "team/contact_kind_delete.html"
    required_caps = Cap.TOURNAMENT_SETTINGS
    listing = kinds.KINDS
    back = "tournament:contact_kinds"
    counted = "contact"

    def count(self):
        return kinds.contacts_of(self.row).count()

    def delete_row(self, move_to):
        target = self.tournament.contact_kinds.filter(pk=parse_pk(move_to)).first()
        return kinds.delete_kind(self.row, move_to=target)
