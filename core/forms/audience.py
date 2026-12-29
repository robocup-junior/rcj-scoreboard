"""The audience tree as a form field (P-C20, AUD-5 b).

One tree for every "Who is it for?": ``AudienceField`` renders the pick list in value mode with
three levels (discipline, section, league), Members and Mentors on each teams section, the
"Additionally include these people" list and the live "This will notify" list. It posts the
value encoding of ``core.audience`` (``name`` for the rows, ``name__contacts`` for the kinds) and
cleans to the audience dict, so a view or a service never sees the encoding.
"""

from django import forms
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core import audience as aud
from core import audience_choices
from core.web.widgets import PickList


def _sub_tick_label(key: str, name: str) -> str:
    """The sub-tick under a teams heading: Members and Mentors as ever (until a host renames
    them), any other kind by its name."""
    plural = {
        "member": ("Member", _("Members")),  # not translated: the stored name
        "mentor": ("Mentor", _("Mentors")),  # not translated: the stored name
    }.get(key)
    return plural[1] if plural and name == plural[0] else name


class AudienceTree(forms.Widget):
    """The widget behind :class:`AudienceField`. ``tournament`` and ``preview_url`` are set by the
    form that owns the field (``AudienceField.bind``); ``live_label`` heads the live list."""

    template_name = "widgets/audience_tree.html"

    def __init__(self, attrs=None, *, mode="full"):
        super().__init__(attrs)
        self.mode = mode
        self.tournament = None
        self.preview_url = ""
        self.directory = None
        self.live_label = _("This will notify:")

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
            choices=audience_choices.tree_choices(d, mode=self.mode),
            group="value",
            noun=pgettext_lazy("after a number", "selected"),
            rows=14,
            search_label=_("Search teams, leagues, referees, volunteers"),
            label=_("Where") if self.mode == "where" else _("Audience"),
        ).render(name, values, {"id": f"{base}_tree"})
        widget = context["widget"]
        widget["mode"] = self.mode
        widget["tree"] = tree
        widget["preview_url"] = self.preview_url
        widget["live_label"] = self.live_label
        if self.mode == "full":
            widget["people"] = PickList(
                choices=audience_choices.people_choices(d),
                group="all",
                noun=pgettext_lazy("after a number", "people"),
                rows=6,
                search_label=_("Search people"),
                label=_("Additional people"),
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
    """Cleans to an audience dict. ``mode="where"`` is the tree of the reminder levels
    (Everyone, discipline, league, team: no sections, people or live list)."""

    widget = AudienceTree
    default_error_messages = {
        "required": _("Choose who it is for: tick Everyone in the tournament, or pick a group."),
    }

    def __init__(self, *, mode="full", **kwargs):
        kwargs.setdefault("label", _("Who is it for?"))
        kwargs["widget"] = AudienceTree(mode=mode)
        super().__init__(**kwargs)
        self.mode = mode
        self.tournament = None
        self.directory = None

    def bind(self, tournament, preview_url=""):
        """Give the field the tournament it offers (call it from the form's ``__init__``)."""
        self.tournament = tournament
        self.directory = aud.Directory(tournament)
        self.widget.tournament = tournament
        self.widget.directory = self.directory
        self.widget.preview_url = preview_url

    def prepare_value(self, value):
        if isinstance(value, dict):
            return aud.to_values(value, self._disciplines())
        return list(value or [])

    def _disciplines(self):
        return None if self.directory is None else set(self.directory.by_discipline)

    def to_python(self, value):
        if value in self.empty_values:
            return aud.empty()
        if isinstance(value, dict):
            return value
        unknown: list = []
        found = aud.from_values(value, directory=self.directory, unknown=unknown)
        if unknown:
            raise forms.ValidationError(
                _("Choose groups and people of this tournament."), code="invalid_choice"
            )
        return found

    def validate(self, value):
        if self.required and not (
            value.get("everyone")
            or value.get("disciplines")
            or value.get("sections")
            or value.get("people")
        ):
            raise forms.ValidationError(self.error_messages["required"], code="required")

    def has_changed(self, initial, data):
        initial = initial if isinstance(initial, dict) else {}
        return aud.to_values(initial, self._disciplines()) != sorted(data or [])
