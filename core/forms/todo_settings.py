"""The to-do settings of a tournament or of the site (``core.setup.todo_rules``)."""

import json
from collections import defaultdict
from functools import cached_property

from auditlog.models import LogEntry
from django import forms

from core.concurrency import FORM_STALE, posted_token_matches, snapshot_token
from core.models import League, ReminderRule
from core.setup.todo_rules import (
    AFTER,
    BEFORE,
    GROUPS,
    LONGEST,
    NOW,
    TodoRules,
    Value,
    editable_kinds,
    inherited,
    rows_of,
    save_rule,
)
from core.setup.todo_rules import (
    kinds as all_kinds,
)
from core.web.widgets import PickList

#: The unit that says "no number": it appears as soon as it applies.
ASAP = "asap"
_MINUTES = (("minutes", 1), ("hours", 60), ("days", 1440))
_SECONDS = (("seconds", 1), ("minutes", 60), ("hours", 3600), ("days", 86400))


def _units(kind):
    return {BEFORE: _MINUTES, AFTER: _SECONDS}.get(kind.number_key, ())


def _split(number: int, units) -> tuple[int, str]:
    """``(4, "hours")`` for 240 minutes: the largest unit that needs no fraction."""
    if number == 0:
        return 0, units[0][0]
    name, size = next(u for u in reversed(units) if number % u[1] == 0)
    return number // size, name


def _span(number: int, units) -> str:
    count, unit = _split(number, units)
    return f"{count} {unit[:-1] if count == 1 else unit}"


def words(kind, number) -> str:
    """ "4 hours", "5 failed attempts": the number as the page says it."""
    if number is None:
        return ""
    units = _units(kind)
    return _span(number, units) if units else f"{number} {kind.unit}".strip()


class TodoSettingsForm(forms.Form):
    """One line per kind. ``tournament`` None: the site's own to-dos and the defaults of every
    tournament. ``steps``: only these kinds, for a page about one subject.

    A line has at most ``on_<step>``, the number of when it appears (``n_``, its unit ``u_``) and
    the time before it is due from which it stands under Now (``w_``, its unit ``x_``)."""

    token = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, data=None, *, tournament, steps=(), league=None, sport=""):
        super().__init__(data)
        self.tournament = tournament
        self.place = {"league": league, "sport": sport}
        kinds = editable_kinds(tournament, league.league_type if league else sport)
        self.kinds = [k for k in kinds if not steps or k.step in steps]
        categories = [kind.category for kind in self.kinds]
        rows = list(rows_of(tournament).filter(category__in=categories).order_by("pk"))
        here = league and league.pk, sport
        self.saved = [row for row in rows if (row.league_id, row.discipline) == here]
        #: By category, the narrower places with a row of their own: "SV", "Soccer".
        self.narrower = self._narrower(rows)
        rules = TodoRules.load(tournament)
        self.inherited = inherited(tournament, **self.place)
        common_number = rules.at(all_kinds()[NOW], **self.place).number
        #: "4 hours": the common start of Now.
        self.common_now = _span(common_number, _MINUTES)
        self.common_number = common_number
        # How it is e-mailed is not on the page yet: nothing sends mail about to-dos.
        self.mail = {}
        #: By step, the settings in force here.
        self.current = {kind.step: rules.at(kind, **self.place) for kind in self.kinds}
        for kind in self.kinds:
            now = self.current[kind.step]
            self.mail[kind.step] = now.mail
            if not kind.always:
                self.fields[f"on_{kind.step}"] = forms.BooleanField(
                    label=kind.label, required=False, initial=now.on
                )
            if kind.number_key:
                self._number("n", "u", kind, now.number, _units(kind), "", kind.default is None)
            if kind.due:
                self._number("w", "x", kind, self._now(now), _MINUTES, ": Now")
        self.fields["token"].initial = self._token()

    def _number(self, number_name, unit_name, kind, number, units, what, optional=False) -> None:
        """A number and its unit. ``optional``: the first unit is "as soon as it applies"."""
        count, unit = _split(number, units) if units and number is not None else (number, ASAP)
        self.fields[f"{number_name}_{kind.step}"] = forms.IntegerField(
            label=f"{kind.label}{what}",
            initial=count,
            min_value=0,
            required=False,
            widget=forms.NumberInput(attrs={"class": "form-control"}),
        )
        if units:
            choices = [(name, name) for name, _ in units]
            self.fields[f"{unit_name}_{kind.step}"] = forms.ChoiceField(
                label=f"Unit of {kind.label}{what}",
                initial=unit,
                choices=[(ASAP, "as soon as it applies"), *choices] if optional else choices,
                widget=PickList(single=True, label=f"Unit of {kind.label}{what}"),
            )

    def _narrower(self, rows) -> dict[str, list[str]]:
        if self.tournament is None or self.place["league"]:
            return {}
        found = defaultdict(list)
        for row in rows:
            if row.discipline and not self.place["sport"]:
                found[row.category].append(str(League.Type(row.discipline).label))
        for row in rows:
            league = self._leagues.get(row.league_id)
            if league and self.place["sport"] in ("", league.league_type):
                found[row.category].append(league.abbrev)
        return found

    @cached_property
    def _leagues(self) -> dict:
        return {league.pk: league for league in self.tournament.leagues.order_by("order", "name")}

    def _token(self) -> str:
        shown = {kind.step for kind in self.kinds}
        return snapshot_token(
            self.tournament or ReminderRule(),
            {
                "own": [[row.pk, row.reminders] for row in self.saved],
                "common": self.common_number,
                # A line left alone must not pin the default the page was opened with.
                "inherited": [
                    [step, value.on, value.number, value.now, value.mail]
                    for step, (value, _source) in self.inherited.items()
                    if step in shown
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
        own = {row.category for row in self.saved}

        def row(kind):
            fields = {
                name: self[f"{prefix}_{kind.step}"]
                if f"{prefix}_{kind.step}" in self.fields
                else None
                for name, prefix in (
                    ("on", "on"),
                    ("number", "n"),
                    ("unit", "u"),
                    ("now", "w"),
                    ("now_unit", "x"),
                )
            }
            return {
                **fields,
                "kind": kind,
                "default": self.default_text(kind),
                "reset": self._shown(kind, self.inherited[kind.step][0]),
                "saved": self._shown(kind, self.current[kind.step]),
                "own": kind.category in own,
                "source": self.inherited[kind.step][1],
                "narrower": self.narrower.get(kind.category, []),
                "errors": any(field and field.errors for field in fields.values()),
            }

        return [row(kind) for kind in self.kinds]

    @property
    def groups(self) -> list[dict]:
        """The rows by area, in the order of :data:`GROUPS`: ``{name, rows, own, errors}``."""
        rows = self.rows
        found = []
        for name in (*GROUPS, ""):
            if mine := [row for row in rows if row["kind"].group == name]:
                found.append(
                    {
                        "name": name or "Other",
                        "rows": mine,
                        "own": sum(row["own"] for row in mine),
                        "errors": any(row["errors"] for row in mine),
                    }
                )
        return found

    def _now(self, value) -> int:
        """Minutes before it is due from which a to-do stands under Now."""
        return self.common_number if value.now is None else value.now

    def _shown(self, kind, value) -> str:
        """What the fields of a line show for ``value``, as JSON for the page's script."""
        fields = {} if kind.always else {"on": value.on}
        if kind.number_key:
            units = _units(kind)
            count, unit = value.number, ""
            if units:
                count, unit = ("", ASAP) if count is None else _split(count, units)
            fields |= {"n": count, "u": unit}
        if kind.due:
            count, unit = _split(self._now(value), _MINUTES)
            fields |= {"w": count, "x": unit}
        return json.dumps(fields)

    def default_text(self, kind) -> str:
        value, _source = self.inherited[kind.step]
        if not value.on:
            return "Off"
        text = words(kind, value.number) or "As soon as it applies"
        if kind.due:
            text += f", Now from {_span(self._now(value), _MINUTES)}"
        return text

    def clean(self):
        cleaned = super().clean()
        if not posted_token_matches(self._token(), self.data):
            raise forms.ValidationError(self._changed_by(), code="stale")
        for kind in self.kinds:
            names = [f"{prefix}_{kind.step}" for prefix in ("n", "w")]
            off = not kind.always and not cleaned[f"on_{kind.step}"]
            if off or self.data.get("reset") == kind.step:
                for name in names:
                    self.errors.pop(name, None)
                    cleaned[name] = None
                continue
            appears, now = names
            if cleaned.get(f"u_{kind.step}") == ASAP:
                self.errors.pop(appears, None)
                cleaned[appears] = None
            elif appears in self.fields and appears not in self.errors:
                if cleaned[appears] is None:
                    self.add_error(appears, "Enter a number.")
                else:
                    self._scale(appears, f"u_{kind.step}", _units(kind), *kind.bounds, kind)
            if now in self.fields and now not in self.errors:
                self._scale(now, f"x_{kind.step}", _MINUTES, 0, LONGEST, kind)
                # A line left alone keeps what it inherits; else the common time is none of its
                # own, so that it follows when that changes.
                base, _source = self.inherited[kind.step]
                if cleaned[now] == self._now(base):
                    cleaned[now] = base.now
                elif cleaned[now] == self.common_number:
                    cleaned[now] = None
        return cleaned

    def _scale(self, name, unit_name, units, low, high, kind) -> None:
        """``cleaned_data[name]`` in the smallest unit, or an error; empty stays empty."""
        number = self.cleaned_data[name]
        if number is None:
            return
        number *= dict(units).get(self.cleaned_data.get(unit_name), 1)
        if not low <= number <= high:
            low, high = (
                (_span(n, units) for n in (low, high))
                if units
                else (words(kind, low), words(kind, high))
            )
            self.add_error(name, f"Enter a value from {low} to {high}.")
        else:
            self.cleaned_data[name] = number

    def save(self, *, by) -> None:
        own = {row.category: row for row in self.saved}
        for kind in self.kinds:
            base, _source = self.inherited[kind.step]
            on = self.cleaned_data.get(f"on_{kind.step}", True)
            value = Value(
                on,
                self.cleaned_data.get(f"n_{kind.step}") if on else kind.default,
                self.cleaned_data.get(f"w_{kind.step}"),
                self.mail[kind.step],
            )
            if self.data.get("reset") == kind.step:
                value = base
            save_rule(
                self.tournament,
                kind.step,
                value,
                by=by,
                base=base,
                row=own.get(kind.category),
                **self.place,
            )
