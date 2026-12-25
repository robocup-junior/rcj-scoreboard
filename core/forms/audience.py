"""The audience tree as a form field.

One tree for every "Who is it for?": ``AudienceField`` renders the pick list in value mode with
three levels (discipline, section, league), Members and Mentors on each teams section, the
"Additionally include these people" list and the live "This will notify" list. It posts the
value encoding of ``core.audience`` (``name`` for the rows, ``name__contacts`` for the kinds) and
cleans to an ``Audience``, so a view or a service never sees the encoding.
"""

from django import forms

from core.audience import Audience, Directory
from core.audience_choices import people_choices, tree_choices
from core.web.widgets import PickList


def _sub_tick_label(key: str, name: str) -> str:
    """The sub-tick under a teams heading: Members and Mentors as ever (until a host renames
    them), any other kind by its name."""
    plural = {"member": ("Member", "Members"), "mentor": ("Mentor", "Mentors")}.get(key)
    return plural[1] if plural and name == plural[0] else name


class AudienceTree(forms.Widget):
    """The widget behind :class:`AudienceField`. ``tournament`` and ``preview_url`` are set by the
    form that owns the field (``AudienceField.bind``); ``live_label`` heads the live list."""

    template_name = "widgets/audience_tree.html"

    def __init__(self, *, mode):
        super().__init__()
        self.mode = mode
        self.tournament = None
        self.preview_url = ""
        self.directory = None
        self.live_label = "This will notify:"

    def value_from_datadict(self, data, files, name):
        if not hasattr(data, "getlist"):
            return data.get(name)
        if name not in data and f"{name}__contacts" not in data:
            return None
        return [*data.getlist(name), *data.getlist(f"{name}__contacts")]

    def value_omitted_from_data(self, data, files, name):
        return name not in data and f"{name}__contacts" not in data

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        values = list(value or [])
        d = self.directory
        base = (attrs or {}).get("id") or f"id_{name}"
        tree = PickList(
            choices=tree_choices(d, mode=self.mode),
            group="value",
            noun="selected",
            rows=14,
            search_label="Search teams, leagues, referees, volunteers",
            label="Where" if self.mode == "where" else "Audience",
        ).render(name, values, {"id": f"{base}_tree"})
        widget = context["widget"]
        widget["mode"] = self.mode
        widget["tree"] = tree
        widget["preview_url"] = self.preview_url
        widget["live_label"] = self.live_label
        if self.mode == "full":
            widget["people"] = PickList(
                choices=people_choices(d),
                group="all",
                noun="people",
                rows=6,
                search_label="Search people",
                label="Additional people",
            ).render(name, values, {"id": f"{base}_people"})
            have = {v for v in values if v.startswith("c:")}
            kinds = []
            for discipline in d.by_discipline:
                asked = any(v.startswith(f"c:{discipline}:") for v in have)
                for kind in d.contact_kinds:
                    kinds.append(
                        {
                            "value": f"c:{discipline}:{kind}",
                            "discipline": discipline,
                            "kind": kind,
                            "label": _sub_tick_label(kind, d.contact_names.get(kind, kind)),
                            "on": f"c:{discipline}:{kind}" in have or not asked,
                        }
                    )
            widget["contacts"] = kinds
        return context


class AudienceField(forms.Field):
    """Its initial and cleaned value is an ``Audience``. ``mode="where"`` is the tree of
    the reminder levels (Everyone, discipline, league, team: no sections, people or live list)."""

    default_error_messages = {
        "required": "Choose who it is for: tick Everyone in the tournament, or pick a group.",
    }

    def __init__(self, *, mode="full", **kwargs):
        kwargs.setdefault("label", "Who is it for?")
        kwargs["widget"] = AudienceTree(mode=mode)
        super().__init__(**kwargs)
        self.mode = mode
        self.tournament = None
        self.directory = None

    def bind(self, tournament, preview_url=""):
        """Give the field the tournament it offers (call it from the form's ``__init__``)."""
        self.tournament = tournament
        self.directory = Directory(tournament)
        self.widget.tournament = tournament
        self.widget.directory = self.directory
        self.widget.preview_url = preview_url

    def prepare_value(self, value):
        if isinstance(value, Audience):
            return self._ticked(value)
        return list(value or [])

    def _ticked(self, audience):
        return audience.to_values(self.directory and self.directory.by_discipline)

    def to_python(self, value):
        if value in self.empty_values:
            return Audience()
        unknown: list = []
        found = Audience.from_values(value, self.directory, unknown)
        if unknown:
            raise forms.ValidationError(
                "Choose groups and people of this tournament.", code="invalid_choice"
            )
        return found

    def validate(self, value):
        if self.required and value.is_empty:
            raise forms.ValidationError(self.error_messages["required"], code="required")

    def has_changed(self, initial, data):
        initial = initial if isinstance(initial, Audience) else Audience()
        return self._ticked(initial) != sorted(data or [])
