"""Forms of the venue requirements: a line, a node of the tree, a team row, an item, a type.

What a row hangs on (its node, its tournament) is chosen by the page, not by a field. Django
checks a unique constraint only when every field of it is on the form, so ``_OwnedForm`` checks
the name against its siblings itself.
"""

from django import forms

from core.concurrency import ModelForm
from core.locreq.models import ReqItem, ReqItemType, ReqLine, ReqNode, ReqTeamEstimate
from core.web.widgets import PickList


def _pick(label: str) -> PickList:
    return PickList(single=True, label=label)


class _OwnedForm(ModelForm):
    owner_field = ""
    unique_field = "name"
    taken = "There is already one with this name."

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance._state.adding:
            setattr(self.instance, self.owner_field, owner)
        self.owner = getattr(self.instance, self.owner_field)

    def siblings(self):
        rows = type(self.instance)._default_manager.filter(**{self.owner_field: self.owner})
        return rows.exclude(pk=self.instance.pk)

    def clean(self):
        cleaned = super().clean()
        value = cleaned.get(self.unique_field)
        if value and self.siblings().filter(**{f"{self.unique_field}__iexact": value}).exists():
            self.add_error(self.unique_field, self.taken)
        return cleaned

    def save(self, commit=True):
        if self.instance._state.adding and hasattr(self.instance, "position"):
            last = self.siblings().order_by("-position").values_list("position", flat=True)
            self.instance.position = (last.first() or 0) + 1
        return super().save(commit)


class ReqLineForm(ModelForm):
    """A line of a node, or a part of a line (``part_of``).

    The item is picked from the list or named anew: a new name becomes an item of the type
    picked with it. A new line starts league-specific when its item is.
    """

    new_item = forms.CharField(
        label="Or a new item",
        max_length=120,
        required=False,
        help_text="Only when the list above does not have it. Name one thing, without a size.",
    )
    new_item_type = forms.ModelChoiceField(
        label="Type of the new item",
        queryset=ReqItemType.objects.none(),
        required=False,
        widget=_pick("Type of the new item"),
    )

    class Meta:
        model = ReqLine
        fields = [
            "item",
            "new_item",
            "new_item_type",
            "specification",
            "quantity",
            "unit",
            "basis",
            "per_n",
            "spare",
            "reach",
            "place",
            "provider",
            "priority",
            "league_specific",
        ]
        labels = {
            "specification": "Size, kind or detail",
            "quantity": "How many",
            "unit": "Counted in",
            "basis": "Counted",
            "per_n": "For every",
            "spare": "Spare",
            "reach": "Where it is counted",
            "place": "Where it is needed",
            "provider": "Who provides it",
            "league_specific": "Name it for this league alone on the order list",
        }
        widgets = {
            "item": PickList(single=True, label="Item", group_by=lambda item: item.type.name),
            "unit": _pick("Counted in"),
            "basis": _pick("Counted"),
            "reach": _pick("Where it is counted"),
            "place": _pick("Where it is needed"),
            "provider": _pick("Who provides it"),
            "priority": _pick("Priority"),
        }

    def __init__(self, *args, node: ReqNode, part_of: ReqLine | None = None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        line = self.instance
        if line._state.adding:
            line.node, line.parent, line.created_by = node, part_of, user
            del self.fields["league_specific"]
        self.node = line.node
        tournament = self.node.tournament
        items = ReqItem.objects.filter(tournament=tournament).select_related("type")
        self.fields["item"].queryset = items.filter(is_active=True) | items.filter(pk=line.item_id)
        self.fields["item"].required = False
        self.fields["new_item_type"].queryset = ReqItemType.objects.filter(tournament=tournament)
        if line.parent_id:
            for name in ("basis", "per_n", "reach", "place"):
                del self.fields[name]
            self.fields["quantity"].label = f"How many per one {line.parent.item.name}"
            return
        basis = ReqLine.Basis
        self.fields["basis"].choices = [c for c in basis.choices if c[0] != basis.PARENT]
        reaches = ReqLine.reaches_for(self.node.kind)
        if len(reaches) == 1:
            del self.fields["reach"], self.fields["place"]
        else:
            self.fields["reach"].choices = [c for c in ReqLine.Reach.choices if c[0] in reaches]
            place = ReqLine.Place
            self.fields["place"].choices = [c for c in place.choices if c[0] != place.AREA]
            self.fields["place"].required = False
            self.fields[
                "place"
            ].help_text = "Not asked for a line that is counted for every competition area."

    def clean(self):
        cleaned = super().clean()
        item, name = cleaned.get("item"), (cleaned.get("new_item") or "").strip()
        if item and name:
            self.add_error("new_item", "Pick an item or name a new one, not both.")
        elif name:
            known = ReqItem.objects.filter(tournament=self.node.tournament, name__iexact=name)
            if existing := known.first():
                if existing.is_active:
                    cleaned["item"] = existing
                else:
                    self.add_error(
                        "new_item",
                        f"{existing.name} is on the list but no longer offered. "
                        "Ask the organizers to offer it again.",
                    )
            elif not cleaned.get("new_item_type"):
                self.add_error("new_item_type", "Pick the type of the new item.")
        elif not item:
            self.add_error("item", "Pick an item or name a new one.")
        if "place" in self.fields:
            if cleaned.get("reach") == ReqLine.Reach.AREAS:
                cleaned["place"] = ReqLine.Place.AREA
            elif not cleaned.get("place"):
                self.add_error("place", "Pick where it is needed.")
        return cleaned

    def _post_clean(self):
        # The model checks the line with an item on it; a new item exists only after the save.
        if self.cleaned_data.get("item"):
            self.instance.item = self.cleaned_data["item"]
        super()._post_clean()

    def save(self, commit=True):
        line = self.instance
        adding = line._state.adding
        if not self.cleaned_data.get("item"):
            item = ReqItem(
                tournament=self.node.tournament,
                type=self.cleaned_data["new_item_type"],
                name=self.cleaned_data["new_item"].strip(),
            )
            item.full_clean()
            item.save()
            line.item = item
        if adding:
            line.league_specific = line.item.league_specific
            siblings = ReqLine.objects.filter(node=line.node, parent=line.parent)
            last = siblings.order_by("-position").values_list("position", flat=True).first()
            line.position = (last or 0) + 1
        line = super().save(commit)
        if not adding and not line.parent_id:
            # A part goes where its line goes.
            for part in line.parts.exclude(reach=line.reach, place=line.place):
                part.reach, part.place = line.reach, line.place
                part.save(update_fields=["reach", "place", "updated_at"])
        return line


class ReqNodeForm(_OwnedForm):
    """A level, a league or a competition area; the fields follow the kind."""

    owner_field = "parent"
    taken = "There is already one with this name here."

    class Meta:
        model = ReqNode
        fields = ["name", "short_name", "count", "count_min", "length_m", "width_m", "divisions"]
        labels = {
            "short_name": "Short name",
            "count": "How many",
            "count_min": "Fewest that work",
            "length_m": "Length (m)",
            "width_m": "Width (m)",
            "divisions": "Divisions that compete here",
        }
        widgets = {"divisions": PickList(label="Divisions that compete here")}

    def __init__(self, *args, owner, kind="", tournament=None, league=None, **kwargs):
        super().__init__(*args, owner=owner, **kwargs)
        node = self.instance
        if node._state.adding:
            node.kind, node.tournament = kind, tournament
        if node.is_area:
            del self.fields["short_name"]
            self.fields["divisions"].queryset = ReqTeamEstimate.objects.filter(node=league)
        else:
            for name in ("count", "count_min", "length_m", "width_m", "divisions"):
                del self.fields[name]

    def siblings(self):
        # The top level has no parent: without the tournament, every tournament's would match.
        return super().siblings().filter(tournament=self.instance.tournament)

    def clean(self):
        cleaned = super().clean()
        count, fewest = cleaned.get("count"), cleaned.get("count_min")
        if count is not None and fewest is not None and fewest > count:
            self.add_error("count_min", "The fewest that work cannot be more than how many.")
        return cleaned


class ReqTeamEstimateForm(_OwnedForm):
    owner_field = "node"
    unique_field = "label"
    taken = "This league already has a row with this name."

    class Meta:
        model = ReqTeamEstimate
        fields = [
            "label",
            "registered_last_season",
            "teams_min",
            "teams_expected",
            "teams_max",
            "members_per_team",
        ]
        labels = {
            "label": "Division",
            "registered_last_season": "Teams last season",
            "teams_min": "Teams at least",
            "teams_expected": "Teams expected",
            "teams_max": "Teams at most",
            "members_per_team": "Team members per team",
        }
        help_texts = {
            "teams_expected": "The lines counted per team use this number.",
            "members_per_team": "The average, for example 4.5.",
        }

    def clean(self):
        cleaned = super().clean()
        low, expected, high = (cleaned.get(f"teams_{k}") for k in ("min", "expected", "max"))
        if None not in (low, expected, high) and not low <= expected <= high:
            self.add_error("teams_expected", "Expected lies between at least and at most.")
        return cleaned


class ReqItemTypeForm(_OwnedForm):
    owner_field = "tournament"
    taken = "There is already a type with this name."

    class Meta:
        model = ReqItemType
        fields = ["name"]


class ReqItemForm(_OwnedForm):
    owner_field = "tournament"
    taken = "There is already an item with this name."

    class Meta:
        model = ReqItem
        fields = ["name", "type", "league_specific", "is_active"]
        labels = {"league_specific": "League-specific", "is_active": "Offered for new lines"}
        widgets = {"type": _pick("Type")}

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, owner=owner, **kwargs)
        self.fields["type"].queryset = ReqItemType.objects.filter(tournament=self.owner)
