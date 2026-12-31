"""The to-do settings of a tournament or of the site (``core.setup.todo_rules``)."""

from auditlog.models import LogEntry
from django import forms

from core.concurrency import FORM_STALE, posted_token_matches, snapshot_token
from core.models import ReminderRule
from core.setup.todo_rules import (
    AFTER,
    BEFORE,
    TodoRules,
    Value,
    editable_kinds,
    inherited,
    rows_of,
    save_rule,
)
from core.web.widgets import PickList

_MINUTE_UNITS = (("minutes", 1), ("hours", 60), ("days", 1440))
_SECOND_UNITS = (("seconds", 1), ("minutes", 60), ("hours", 3600), ("days", 86400))


def _units(kind):
    return {BEFORE: _MINUTE_UNITS, AFTER: _SECOND_UNITS}.get(kind.entry_key, ())


def _split(number: int, units) -> tuple[int, str]:
    """``(4, "hours")`` for 240 minutes: the largest unit that needs no fraction."""
    if number == 0:
        return 0, units[0][0]
    name, size = next(u for u in reversed(units) if number % u[1] == 0)
    return number // size, name


def words(kind, number) -> str:
    """ "4 hours", "5 failed attempts": the number as the page says it."""
    if number is None:
        return ""
    units = _units(kind)
    if not units:
        return f"{number} {kind.unit}".strip()
    count, unit = _split(number, units)
    return f"{count} {unit[:-1] if count == 1 else unit}"


class TodoSettingsForm(forms.Form):
    """One line per kind. ``tournament`` None: the site's own to-dos and the defaults of every
    tournament. ``steps``: only these kinds, for a page about one subject."""

    token = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, data=None, *, tournament, steps=()):
        super().__init__(data)
        self.tournament = tournament
        self.kinds = [k for k in editable_kinds(tournament) if not steps or k.step in steps]
        categories = [kind.category for kind in self.kinds]
        self.saved = list(rows_of(tournament).filter(category__in=categories).order_by("pk"))
        rules = TodoRules.load(tournament)
        self.inherited = inherited(tournament)
        # Not on the page yet: nothing sends mail about to-dos.
        self.urgent = {}
        for kind in self.kinds:
            now = rules.value(kind.step)
            self.urgent[kind.step] = now.urgent
            if kind.can_be_off:
                self.fields[f"on_{kind.step}"] = forms.BooleanField(
                    label=kind.label, required=False, initial=now.on
                )
            if now.number is None:
                continue
            units = _units(kind)
            number, unit = _split(now.number, units) if units else (now.number, "")
            self.fields[f"n_{kind.step}"] = forms.IntegerField(
                label=kind.label, initial=number, min_value=0, required=False
            )
            if units:
                self.fields[f"u_{kind.step}"] = forms.ChoiceField(
                    label=f"Unit of {kind.label}",
                    initial=unit,
                    choices=[(name, name) for name, _ in units],
                    widget=PickList(single=True, label=f"Unit of {kind.label}"),
                )
        self.fields["token"].initial = self._token()
        for field in self.fields.values():
            if isinstance(field, forms.BooleanField):
                field.widget.attrs["class"] = "form-check-input"
            elif isinstance(field, forms.IntegerField):
                field.widget.attrs |= {"class": "form-control", "style": "width: 7rem"}

    def _token(self) -> str:
        return snapshot_token(
            self.tournament or ReminderRule(),
            {
                "own": [[row.pk, row.reminders] for row in self.saved],
                # A line left alone must not pin the default the page was opened with.
                "inherited": [
                    [step, value.on, value.number, value.urgent]
                    for step, value in self.inherited.items()
                    if any(kind.step == step for kind in self.kinds)
                ],
            },
        )

    def _changed_by(self) -> str:
        """Who saved the settings since: a saved, added or removed row, the last one."""
        place = f"(tournament {self.tournament.pk})" if self.tournament else "(site)"
        entry = (
            LogEntry.objects.get_for_model(ReminderRule)
            .filter(object_repr__startswith="To-do setting ", object_repr__endswith=place)
            .select_related("actor")
            .order_by("-timestamp", "-pk")
            .first()
        )
        if entry is None or entry.actor is None:
            return FORM_STALE
        who = entry.actor.get_full_name() or str(entry.actor)
        return f"{who} changed the to-do settings since you opened this page. Nothing was saved."

    @property
    def stale(self) -> bool:
        return self.has_error("__all__", "stale")

    @property
    def has_site_kinds(self) -> bool:
        return any(kind.site for kind in self.kinds)

    @property
    def rows(self) -> list[dict]:
        def bound(prefix, kind):
            name = f"{prefix}_{kind.step}"
            return self[name] if name in self.fields else None

        own = {row.category for row in self.saved}
        return [
            {
                "kind": kind,
                "on": bound("on", kind),
                "number": bound("n", kind),
                "unit": bound("u", kind),
                "default": self.default_text(kind),
                "own": kind.category in own,
            }
            for kind in self.kinds
        ]

    def default_text(self, kind) -> str:
        value = self.inherited[kind.step]
        if not value.on:
            return "Off"
        return words(kind, value.number) or "On"

    def clean(self):
        cleaned = super().clean()
        if not posted_token_matches(self._token(), self.data):
            raise forms.ValidationError(self._changed_by(), code="stale")
        for kind in self.kinds:
            name = f"n_{kind.step}"
            if name not in self.fields:
                continue
            off = kind.can_be_off and not cleaned[f"on_{kind.step}"]
            if off or self.data.get("reset") == kind.step:
                self.errors.pop(name, None)
                continue
            if name in self.errors:
                continue
            if cleaned[name] is None:
                self.add_error(name, "Enter a number.")
                continue
            size = dict(_units(kind)).get(cleaned.get(f"u_{kind.step}"), 1)
            number = cleaned[name] * size
            if not kind.lowest <= number <= kind.highest:
                self.add_error(
                    name,
                    f"Enter a value from {words(kind, kind.lowest)} to "
                    f"{words(kind, kind.highest)}.",
                )
            cleaned[name] = number
        return cleaned

    def save(self, *, by) -> None:
        for kind in self.kinds:
            base = self.inherited[kind.step]
            value = Value(
                self.cleaned_data.get(f"on_{kind.step}", True),
                self.cleaned_data.get(f"n_{kind.step}"),
                self.urgent[kind.step],
            )
            if self.data.get("reset") == kind.step:
                value = base
            save_rule(self.tournament, kind.step, value, by=by, base=base)
