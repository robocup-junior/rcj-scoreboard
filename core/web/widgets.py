"""The pick list: the one entity chooser of the app (``static/js/picklist.js``).

Server side it is a ``CheckboxSelectMultiple`` with groups, so the POST shape stays
``name=1&name=2`` and every view keeps ``getlist`` / ``cleaned_data``. Groups may nest two
levels deep (discipline, league). Ticking never reorders: the order is the order of the
choices. The script adds search (from 5 rows), sticky headings with "n of m", the count and
Clear, and closes the list into a field that shows the pick and opens the list in a panel;
without it the grouped checkbox list still works.

Single mode (``single=True``)
    radio rows: picking one replaces the previous pick and the form posts one value
    (``name=7``), as for a ``ModelChoiceField``. Headings carry no tick. A choice with value
    ``""`` (``ModelChoiceField``'s ``empty_label``, or a ``("", "None")`` the caller adds) is
    the "none" row; it is left out when the field is required. Django keeps ``empty_label`` for
    a radio widget only with ``blank=True`` (a model form gets it from a ``blank=True`` field).
    Clear picks the "none" row and is not offered without one.

Choices
    flat ``[(value, label), ...]``; grouped ``[(PickGroup("Soccer Entry (SE)"), [(value, label),
    ...]), ...]`` (a plain string works as a group label too); nested groups are a group whose
    list holds further ``(PickGroup, [...])`` pairs. A model field's choices can be grouped
    without touching the queryset by passing ``group_by`` (see :class:`PickList`).

Group modes (one per widget)
    ``group="all"``    the heading tick ticks every shown row of its group (filters).
    ``group="value"``  the heading is itself a value: a checkbox named like the widget with
                       ``PickGroup.value``; its rows are greyed "via <heading>" and stay stored.
"""

import itertools

from django import forms
from django.forms.models import ModelChoiceIterator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

GROUP_ALL = "all"
GROUP_VALUE = "value"


_ids = itertools.count(1)  # the fallback id of a list rendered without one


class PickGroup(str):
    """A group heading: the label, plus the stored ``value`` in group mode ``value``."""

    value: str | None

    def __new__(cls, label, value=None):
        obj = super().__new__(cls, label)
        obj.value = None if value is None else str(value)
        return obj

    def __reduce__(self):
        return (PickGroup, (str(self), self.value))


def _as_path(group):
    if group is None or group == "":
        return ()
    if isinstance(group, (list, tuple)):
        return tuple(g if isinstance(g, PickGroup) else PickGroup(g) for g in group)
    return (group if isinstance(group, PickGroup) else PickGroup(group),)


SELECTED = pgettext_lazy("after a number", "selected")
SEARCH = pgettext_lazy("search field", "Search")
AVAILABLE = _("Available")
PICKED = _("Picked")


class PickList(forms.CheckboxSelectMultiple):
    """Searchable, grouped checkbox (or, ``single``, radio) list. See the module docstring.

    ``group``        ``"all"`` (default) or ``"value"``.
    ``group_by``     optional ``callable(instance) -> PickGroup | str | (outer, inner) | None``
                     for choices that are model instances (``ModelMultipleChoiceField``).
    ``first_group``  a group label that is listed first (the others keep their order).
    ``option_attrs`` extra attributes put on every checkbox, e.g. ``{"data-team": ""}``.
    ``noun``         what the footer counts ("selected" by default; "teams selected").
    ``noun_one``     the same for one ("team selected"); blank: ``noun``.
    ``rows``         visible rows before the list scrolls (default 12).
    ``always_search`` the search box however few rows (else from 5); the script also sets up an
                     empty list then, for rows a page adds (``picklist.add``).
    ``popover``      a filter name ("Leagues"): the closed field is a filter-bar button
                     "Leagues: all" / "Leagues: SE, SL" / "Leagues: 3 selected". Without it the
                     field looks like a form control and shows the pick alone. Either way the
                     list opens under it; a filter or ``data-auto-submit`` form submits on change
                     (see ``static/js/picklist.js``). An empty filter selection means all.
    ``codes``        the closed field shortens "Soccer Entry (SE)" to "SE"; off for choices whose
                     brackets are no code.
    ``empty``        what the field says for an empty selection (default ``"all"`` with
                     ``popover``, else ``"None"``).
    ``submit``       False keeps the list from ever submitting its form (a pick inside a form
                     that other buttons submit).
    ``single``       one value: radio rows (see the module docstring).
    ``select_all``   multi only: a "Select all" tick above the list that ticks or unticks every
                     row the search shows (one ``picklist:change``). Added by the script, so it
                     does not exist without it and is never posted.
    ``label``        the accessible name of a single list's ``radiogroup`` (a fieldset legend
                     names the fieldset, not the group, so every single list sets it) and, without
                     ``popover``, of the field and its panel (blank: the .form-label just before the list, else the
                     fieldset legend).
    """

    template_name = "widgets/picklist.html"
    allow_multiple_selected = True

    class Media:  # only Django admin renders form media; the app's pages load both in base.html
        js = ("js/picklist.js",)
        css = {"all": ("css/rcj-components.css",)}

    def __init__(
        self,
        attrs=None,
        choices=(),
        *,
        group=GROUP_ALL,
        group_by=None,
        first_group=None,
        option_attrs=None,
        noun=SELECTED,
        noun_one="",
        rows=12,
        search_label=SEARCH,
        popover="",
        empty="",
        submit=True,
        single=False,
        label="",
        select_all=False,
        start_empty=False,
        always_search=False,
        codes=True,
    ):
        super().__init__(attrs, choices)
        self.start_empty = start_empty
        self.codes = codes
        if single:
            self.input_type = "radio"
            self.allow_multiple_selected = False
        if group not in (GROUP_ALL, GROUP_VALUE):
            raise ValueError(f"group must be 'all' or 'value', not {group!r}")  # not translated
        self.group = group
        self.group_by = group_by
        self.first_group = first_group
        self.option_attrs = dict(option_attrs or {})
        self.noun = noun
        self.noun_one = noun_one or noun
        self.rows = rows
        self.search_label = search_label
        self.popover = popover
        self.empty = empty or (
            pgettext_lazy("nothing picked in a filter", "all")
            if popover
            else pgettext_lazy("nothing picked in a list", "None")
        )
        self.submit = submit
        self.single = single
        self.always_search = always_search
        self.label = label
        self.select_all = select_all and not single

    def __deepcopy__(self, memo):
        obj = super().__deepcopy__(memo)
        obj.option_attrs = dict(self.option_attrs)
        return obj

    # -- building the tree -------------------------------------------------------------

    def _walk(self, choices, path):
        """Yield ``(path, value, label)`` for every row, flattening nested groups."""
        for value, label in choices:
            if self.single and self.is_required and str(value) == "":
                continue  # a required single list has no "none" row
            if isinstance(label, (list, tuple)):
                yield from self._walk(label, (*path, *_as_path(value)))
                continue
            row_path = path
            if self.group_by is not None and hasattr(value, "instance"):
                row_path = (*path, *_as_path(self.group_by(value.instance)))
            yield row_path, value, label

    def tree(self, name, selected, attrs=None):
        """Nodes of the list: ``{"option": opt}`` rows and ``{"group": ...}`` headings.

        What a ``<select>`` did: a plain list of choices with no empty choice at all (not even
        a required field's, which this widget does not draw) and no value ticks its first row,
        as the select showed and posted its first option. A list with an empty choice, and any
        list of model objects (the select showed "---------"), starts with nothing ticked.
        ``start_empty=True`` leaves nothing ticked either, however often the form is shown (a
        bound re-render has no value), for a pick that must not be guessed."""
        attrs = dict(attrs or {})
        # Rows and group heads link their <label for> to an id: a list rendered without one gets
        # a per-render id, so two lists (even of the same name) never collide.
        base = attrs.get("id") or f"pl_{name}_{next(_ids)}"
        if "id" not in attrs:
            attrs["id"] = base
        selected = {str(v) for v in selected}
        root: list = []
        groups: dict[tuple, dict] = {}
        model = isinstance(self.choices, ModelChoiceIterator)
        choices = [choice for choice in self.choices]  # not list(): a queryset's len() asks twice
        rows = list(self._walk(choices, ()))
        if (
            self.single
            and rows
            and not self.start_empty
            and not model
            and not selected - {""}
            and not _has_blank(choices)
        ):
            first = rows[0][1]
            selected = {str(first.value if hasattr(first, "value") else first)}
        for index, (path, value, label) in enumerate(rows):
            raw = value.value if hasattr(value, "instance") else value
            option = self.create_option(
                name,
                value,
                label,
                str(raw) in selected,
                index,
                attrs={**attrs, **self.option_attrs},
            )
            siblings = root
            for depth in range(len(path)):
                key = tuple(str(g) for g in path[: depth + 1])
                node = groups.get(key)
                if node is None:
                    heading = path[depth]
                    node = {
                        "group": str(heading),
                        "value": heading.value,
                        "depth": depth,
                        "children": [],
                        "total": 0,
                        "ticked": 0,
                        "checked": heading.value is not None and heading.value in selected,
                        "id": f"{base}_g{len(groups)}",
                    }
                    groups[key] = node
                    siblings.append(node)
                node["total"] += 1
                node["ticked"] += 1 if option["selected"] else 0
                siblings = node["children"]
            siblings.append({"option": option})
        if self.first_group is not None:
            root.sort(key=lambda n: 0 if n.get("group") == self.first_group else 1)
        if self.group == GROUP_VALUE:
            self._mark_covered(root, None)
        return root

    def _mark_covered(self, nodes, via):
        """Rows under a ticked group are shown as covered ("via <heading>")."""
        for node in nodes:
            node["via"] = via
            if "group" in node:
                inner = node["group"] if node["checked"] and via is None else via
                self._mark_covered(node["children"], inner)

    def optgroups(self, name, value, attrs=None):
        """The flat option list (kept for code that iterates a widget's options)."""
        flat = []

        def collect(nodes):
            for n in nodes:
                if "option" in n:
                    flat.append(n["option"])
                else:
                    collect(n["children"])

        collect(self.tree(name, value or [], attrs))
        return [(None, flat, 0)]

    def value_from_datadict(self, data, files, name):
        # A blank value (a stale "All teams" option posted by an old form or a script) is "none";
        # in single mode it is the "none" row and stays "", as a ModelChoiceField expects.
        values = super().value_from_datadict(data, files, name)
        if isinstance(values, (list, tuple)):
            return [v for v in values if v != ""]
        return values

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        widget = context["widget"]
        widget["tree"] = self.tree(name, widget["value"], widget["attrs"])
        widget["group_mode"] = self.group
        widget["noun"] = self.noun
        widget["noun_one"] = self.noun_one
        widget["rows"] = self.rows
        widget["search_label"] = self.search_label
        widget["popover"] = self.popover
        widget["empty"] = self.empty
        widget["codes"] = self.codes
        widget["submit"] = self.submit
        widget["single"] = self.single
        widget["label"] = self.label
        widget["select_all"] = self.select_all
        widget["always_search"] = self.always_search
        # render_with_error_aria puts these on the widget; the field button carries them.
        widget["describedby"] = (attrs or {}).get("aria-describedby", "")
        return context


def _has_blank(choices) -> bool:
    """Whether any choice (in any group) has the empty value."""
    for value, label in choices:
        if isinstance(label, (list, tuple)):
            if _has_blank(label):
                return True
        elif str(value) == "":
            return True
    return False


def league_group(league) -> PickGroup:
    """Heading for a league: the full name with its code, "Soccer Entry (SE)"."""
    return PickGroup(f"{league.name} ({league.abbrev})", value=f"league:{league.pk}")


def team_league_group(team) -> PickGroup:
    """``group_by`` for a list of teams: one group per league (needs ``select_related("league")``)."""
    return league_group(team.league)


def league_label(league) -> str:
    return f"{league.name} ({league.abbrev})"


class RankedPicker(forms.SelectMultiple):
    """Two lists, the available choices and the picked ones in order of preference
    (``static/js/ranked_picker.js``), like the slot manager's role ranker.

    The POST shape is one number input per choice, ``<name>_<value>=<rank>`` (blank: not
    picked); without the script those inputs are the form. ``value_from_datadict`` returns
    the picked values best first, so :class:`RankedChoiceField` keeps their order.
    """

    template_name = "widgets/ranked_picker.html"
    use_fieldset = True

    def __init__(
        self,
        attrs=None,
        choices=(),
        *,
        available_label=AVAILABLE,
        picked_label=PICKED,
    ):
        super().__init__(attrs, choices)
        self.available_label = available_label
        self.picked_label = picked_label
        self.hints = {}
        #: ``{value: "group group"}``: what a page script lists each choice for (blank: always).
        self.groups = {}

    def value_from_datadict(self, data, files, name):
        prefix = f"{name}_"
        ranked = []
        for position, key in enumerate(data):
            raw = (data.get(key) or "").strip() if key.startswith(prefix) else ""
            if raw.isdigit() and int(raw) > 0:
                ranked.append((int(raw), position, key.removeprefix(prefix)))
        return [value for _, _, value in sorted(ranked)]

    def value_omitted_from_data(self, data, files, name):
        return False  # nothing picked is a blank list, not a missing field

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        picked = [str(v) for v in value or []]
        items = []
        base_id = context["widget"]["attrs"].get("id") or f"id_{name}"
        for option_value, label in self.choices:
            if option_value == "":
                continue
            key = str(getattr(option_value, "value", option_value))
            items.append(
                {
                    "value": key,
                    "label": label,
                    "hint": self.hints.get(key, ""),
                    "groups": self.groups.get(key, ""),
                    "id": f"{base_id}_{key}",
                    "order": len(items),
                }
            )
        by_value = {item["value"]: item for item in items}
        selected = [by_value[v] for v in picked if v in by_value]
        for rank, item in enumerate(selected, start=1):
            item["rank"] = rank
        context["widget"].update(
            selected=selected,
            available=[item for item in items if item["value"] not in picked],
            available_label=self.available_label,
            picked_label=self.picked_label,
        )
        return context

    def id_for_label(self, id_):
        return ""  # a fieldset legend names the group


class RankedChoiceField(forms.ModelMultipleChoiceField):
    """A ``ModelMultipleChoiceField`` (with :class:`RankedPicker`) whose cleaned value is the
    list of picked objects in the order the person ranked them."""

    widget = RankedPicker

    def clean(self, value):
        found = {str(obj.pk): obj for obj in super().clean(value)}
        return [found[str(pk)] for pk in value or [] if str(pk) in found]
