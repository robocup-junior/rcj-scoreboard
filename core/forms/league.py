"""The league form: scoring, tiebreak order and the league's schedule overrides."""

import datetime
import json
import re

from django import forms
from django.db import transaction
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from core.calendar.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.fields import types as field_types
from core.forms.tournament import _DAY_WINDOW_LABELS, _DAY_WINDOW_WIDGETS
from core.models import (
    SOCCER_GOAL_DIFF_CAP_DEFAULT,
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    TIEBREAK_CRITERIA,
    TIEBREAK_ORDER_DEFAULT,
    League,
    validate_tiebreak_order,
)
from core.web.widgets import PickList
from documents.models import LeagueDocumentDefaults
from rescue.models import RescueLeagueConfig
from soccer.models import LeagueScheduleOverrides, ScheduleTemplate

_SOCCER_SCORING_DEFAULTS = {
    "points_win": SOCCER_POINTS_WIN_DEFAULT,
    "points_draw": SOCCER_POINTS_DRAW_DEFAULT,
    "points_loss": SOCCER_POINTS_LOSS_DEFAULT,
    "bye_home_goals": 10,
}


def clean_league_type_scoring(cleaned_data, *, instance=None, add_error=None):
    """League-type/scoring contract shared by ``LeagueForm`` and the admin.

    Soccer needs every scoring field (``add_error`` reports a gap, else defaults fill
    it); Rescue/OnStage clear the points. ``league_type`` is fixed once the league
    exists: it decides which app owns the league's stages, so a change would leave
    stages owned by the wrong app (and Soccer scoring on a non-Soccer league).
    On create, a Rescue league also needs ``rescue_subleague``.
    """
    existing = instance is not None and instance.pk is not None
    if existing:
        submitted = cleaned_data.get("league_type")
        if submitted is not None and submitted != instance.league_type and add_error is not None:
            add_error("league_type", "What a league plays cannot be changed after creation.")
        cleaned_data["league_type"] = instance.league_type
    league_type = cleaned_data.get("league_type")
    if league_type == League.Type.SOCCER:
        for field_name, default in _SOCCER_SCORING_DEFAULTS.items():
            if cleaned_data.get(field_name) in (None, ""):
                if add_error is not None:
                    add_error(field_name, "This field is required for soccer leagues.")
                else:
                    cleaned_data[field_name] = default
    elif league_type in {League.Type.RESCUE, League.Type.ONSTAGE}:
        cleaned_data["points_win"] = None
        cleaned_data["points_draw"] = None
        cleaned_data["points_loss"] = None
        if cleaned_data.get("bye_home_goals") in (None, ""):
            current = getattr(instance, "bye_home_goals", None)
            cleaned_data["bye_home_goals"] = current or _SOCCER_SCORING_DEFAULTS["bye_home_goals"]

    if existing or league_type != League.Type.RESCUE:
        cleaned_data.pop("rescue_subleague", None)
    elif cleaned_data.get("rescue_subleague") in (None, "") and add_error is not None:
        add_error("rescue_subleague", "Choose which Rescue league this competes in.")
    return cleaned_data


def rescue_subleague_field():
    """Create-only form field; the choice is stored by ``rescue.league_provisioning``."""
    return forms.ChoiceField(
        choices=[("", "---------"), *RescueLeagueConfig.Subleague.choices],
        required=False,
        help_text=(
            "Rescue only: which of the five source leagues this competes in. A Main "
            "competition stage is created automatically. "
            "Cannot be changed later."
        ),
        widget=PickList(single=True, label="Rescue subleague"),
    )


def _normalise_criterion(raw):
    return str(raw).strip().lower().replace(" ", "_").replace("-", "_")


class TiebreakOrderWidget(forms.Widget):
    """Drag-and-drop order editor (``js/tiebreak_order_editor.js``) over a no-JS fallback.

    The fallback is a multi-select plus one position number per criterion. The script hides
    it and posts the chosen order as ``<name>__list`` (comma-separated, may be empty). The
    hidden ``<name>__sent`` marker tells "nothing chosen" (points only) from "field absent".
    """

    def __init__(self, attrs=None):
        super().__init__(attrs)

    class Media:
        js = ("js/tiebreak_order_editor.js",)

    def value_omitted_from_data(self, data, files, name):
        return f"{name}__sent" not in data

    def value_from_datadict(self, data, files, name):
        if f"{name}__sent" not in data and name not in data and f"{name}__list" not in data:
            return None
        if f"{name}__list" in data:
            return [
                p for p in (_normalise_criterion(x) for x in data[f"{name}__list"].split(",")) if p
            ]
        keys = list(TIEBREAK_CRITERIA)

        def position(key):
            raw = str(data.get(f"{name}__pos_{key}", "")).strip()
            return (int(raw) if raw.isdigit() else 10_000, keys.index(key) if key in keys else 0)

        chosen = [_normalise_criterion(x) for x in _getlist(data, name)]
        return sorted(dict.fromkeys(chosen), key=position)

    def format_value(self, value):
        if isinstance(value, str):
            return [p for p in (_normalise_criterion(x) for x in value.split(",")) if p]
        return list(value or [])

    def render(self, name, value, attrs=None, renderer=None):
        chosen = self.format_value(value)
        wid = (attrs or {}).get("id") or f"id_{name}"
        options = format_html_join(
            "",
            '<option value="{}"{}>{}</option>',
            (
                (key, mark_safe(" selected") if key in chosen else "", label)
                for key, label in TIEBREAK_CRITERIA.items()
            ),
        )
        positions = format_html_join(
            "",
            '<label class="tiebreak-pos">{} <input type="number" min="1" max="{}" '
            'class="form-control form-control-sm" name="{}__pos_{}" value="{}"></label>',
            (
                (
                    label,
                    len(TIEBREAK_CRITERIA),
                    name,
                    key,
                    chosen.index(key) + 1 if key in chosen else "",
                )
                for key, label in TIEBREAK_CRITERIA.items()
            ),
        )
        return format_html(
            '<div class="tiebreak-editor" data-tiebreak-editor data-name="{name}" '
            "data-criteria='{criteria}'>"
            '<input type="hidden" name="{name}__sent" value="1">'
            '<div class="tiebreak-fallback" data-tiebreak-fallback>'
            '<select multiple size="{size}" class="form-select" id="{wid}" name="{name}">{options}</select>'
            '<div class="tiebreak-positions">Order numbers (1 = first): {positions}</div>'
            "</div></div>",
            name=name,
            criteria=json.dumps(TIEBREAK_CRITERIA),
            size=len(TIEBREAK_CRITERIA),
            wid=wid,
            options=options,
            positions=positions,
        )


def _getlist(data, name):
    return data.getlist(name) if hasattr(data, "getlist") else list(data.get(name) or [])


class TiebreakOrderField(forms.Field):
    """The league's ordered tiebreak criteria; empty means points only (#432)."""

    widget = TiebreakOrderWidget

    def prepare_value(self, value):
        return list(value) if isinstance(value, list | tuple) else value

    def to_python(self, value):
        if value is None:
            return []
        if isinstance(value, list | tuple):
            return [_normalise_criterion(v) for v in value]
        return [p for p in (_normalise_criterion(x) for x in str(value).split(",")) if p]

    def validate(self, value):
        super().validate(value)
        validate_tiebreak_order(value)


def suggested_document_deadline(tournament):
    return tournament.start_date - datetime.timedelta(weeks=3)


class RescueDeadlineForm(forms.Form):
    """Shared by the league picker and the individual league form."""

    document_deadline = forms.DateField(
        label="Rescue document deadline",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}),
        help_text=(
            "New documents start with this date at 23:59 Anywhere on Earth (UTC-12). "
            "Leave blank for no deadline. You can change it on each document."
        ),
    )

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        if tournament:
            self.initial["document_deadline"] = suggested_document_deadline(tournament)

    def clean_document_deadline(self):
        # Older forms omit this key. An explicit empty date clears the suggestion.
        if "document_deadline" not in self.data:
            return self.initial.get("document_deadline")
        return self.cleaned_data["document_deadline"]


class LeagueForm(RescueDeadlineForm, forms.ModelForm):
    """Create or edit a league; ``tournament`` and ``order`` are set by the view.

    ``abbrev`` is a plain CharField so ``clean_abbrev`` can uppercase before
    validating: the model's regex would reject lowercase first, and
    ``validate_unique`` must see the uppercased value to match the
    ``Upper(abbrev)`` unique index.
    """

    abbrev = forms.CharField(max_length=10, label="Short code")
    league_type = forms.ChoiceField(
        choices=League.Type.ordered_choices(),
        initial=League.Type.SOCCER,
        label="What does this league play?",
        help_text=(
            "Soccer, Rescue or OnStage: choose before setting league-specific options. "
            "Cannot be changed after the league is created."
        ),
        widget=PickList(single=True, label="What does this league play?"),
    )
    points_win = forms.IntegerField(
        initial=SOCCER_POINTS_WIN_DEFAULT,
        required=False,
        min_value=0,
        label="Win points",
    )
    points_draw = forms.IntegerField(
        initial=SOCCER_POINTS_DRAW_DEFAULT,
        required=False,
        min_value=0,
        label="Draw points",
    )
    points_loss = forms.IntegerField(
        initial=SOCCER_POINTS_LOSS_DEFAULT,
        required=False,
        min_value=0,
        label="Loss points",
    )
    bye_home_goals = forms.IntegerField(
        initial=10,
        required=False,
        min_value=0,
        label="Goals awarded for a bye",
        help_text="Credited to the team that gets a bye.",
    )
    goal_diff_cap = forms.IntegerField(
        initial=SOCCER_GOAL_DIFF_CAP_DEFAULT,
        required=False,
        min_value=1,
        label="Goal difference cap",
        help_text=(
            "A match counts for at most this goal difference in the standings: with 10, "
            "15:3 counts as 13:3. Results keep the actual score. Leave empty for no cap."
        ),
    )
    tiebreak_order = TiebreakOrderField(
        required=False,
        initial=list(TIEBREAK_ORDER_DEFAULT),
        label="Tiebreak order",
        help_text=(
            "How teams level on points are separated, in order. Drag criteria from the "
            "available box into the list (or remove all for points only). Teams still "
            "level share the place."
        ),
    )
    rescue_subleague = rescue_subleague_field()
    match_duration_minutes = forms.IntegerField(
        min_value=1,
        required=False,
        label="Slot length (minutes)",
        help_text=(
            "Soccer only. The time one match reserves on its field, setup and buffer included. "
            "Leave blank to use the tournament default."
        ),
    )

    grid_anchor = forms.TimeField(
        required=False,
        label="Grid start",
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        help_text=(
            "Soccer only. When this league's first slot of the day starts. "
            "Blank uses the tournament's grid start."
        ),
    )

    class Meta:
        model = League
        fields = [
            "name",
            "abbrev",
            "league_type",
            "points_win",
            "points_draw",
            "points_loss",
            "bye_home_goals",
            "day_starts_at",
            "day_ends_at",
            "tiebreak_order",
            "goal_diff_cap",
            "table_type",
        ]
        labels = _DAY_WINDOW_LABELS
        widgets = _DAY_WINDOW_WIDGETS

    def __init__(self, *args, tournament=None, sport=None, **kwargs):
        """``sport``: a new league opened from that sport's overview plays it, no other."""
        super().__init__(*args, tournament=tournament, **kwargs)
        if sport and not self.instance.pk:
            field = self.fields["league_type"]
            field.choices = [(key, label) for key, label in field.choices if key == sport]
            self.initial["league_type"] = sport  # the model default (soccer) would win otherwise
            field.help_text = "Cannot be changed after the league is created."
        value = getattr(getattr(self.instance, "schedule_overrides", None), "match_duration", None)
        self.initial.setdefault("match_duration_minutes", self._override_minutes(value))
        self.initial.setdefault(
            "grid_anchor",
            getattr(getattr(self.instance, "schedule_overrides", None), "grid_anchor", None),
        )
        if self.instance.pk:
            # Type and subleague are fixed at creation (see clean_league_type_scoring).
            self.fields["league_type"].disabled = True
            self.fields["league_type"].help_text = "Fixed when the league was created."
            self.fields["table_type"].label = "Field type"
            del self.fields["rescue_subleague"]
            if self.instance.league_type == League.Type.RESCUE:
                defaults = getattr(self.instance, "document_defaults", None)
                self.initial["document_deadline"] = defaults.deadline if defaults else None
                self.fields["document_deadline"].help_text += " Existing documents stay unchanged."
            else:
                del self.fields["document_deadline"]
            if not self.is_bound and self.instance.league_type == League.Type.SOCCER:
                for field_name, default in _SOCCER_SCORING_DEFAULTS.items():
                    if getattr(self.instance, field_name) is None:
                        self.initial[field_name] = default
        elif not self.is_bound:
            # A new league starts with the standard soccer scoring, shown in the boxes (the
            # Rescue and OnStage types clear it again on save).
            for field_name, default in _SOCCER_SCORING_DEFAULTS.items():
                self.initial.setdefault(field_name, default)
        # The league's field type: one of the tournament's types (LF-01), or none.
        owner = tournament
        if owner is None and self.instance.tournament_id:
            owner = self.instance.tournament
        if owner is not None:
            self.fields["table_type"] = forms.ChoiceField(
                label=self.fields["table_type"].label,
                help_text=self.fields["table_type"].help_text,
                required=False,
                choices=[("", "None"), *field_types.choices(owner)],
                widget=PickList(single=True, label=self.fields["table_type"].label),
            )
        self.tournament_window = None
        self.suggested_window = None
        self.inherited_minutes = None
        self.inherited_anchor = None
        if tournament is not None:
            self.tournament_window = tournament.time_window()
            template = ScheduleTemplate.objects.filter(tournament=tournament).first()
            if template is not None:
                self.inherited_minutes = self._override_minutes(template.default_match_duration)
                self.inherited_anchor = template.grid_anchor
            if not self.is_bound:
                # The inherited values are shown filled in, so the host can type over them.
                # Saving one unchanged stores nothing (see ``clean``), so a later change of the
                # tournament's value still reaches this league.
                window = self.tournament_window
                if window is not None and self.instance.day_starts_at is None:
                    self.initial["day_starts_at"] = window.starts_at
                    self.initial["day_ends_at"] = window.ends_at
                elif (
                    window is None
                    and self.instance.day_starts_at is None
                    and self.instance.day_ends_at is None
                ):
                    # The tournament has no hours: the one default is shown as a suggestion
                    # that applies when the host leaves it alone (LF-03).
                    self.suggested_window = (DEFAULT_DAY_START, DEFAULT_DAY_END)
                    self.initial["day_starts_at"], self.initial["day_ends_at"] = (
                        self.suggested_window
                    )
                if self.initial.get("match_duration_minutes") is None:
                    self.initial["match_duration_minutes"] = self.inherited_minutes
                if self.initial.get("grid_anchor") is None:
                    self.initial["grid_anchor"] = self.inherited_anchor

    def clean(self):
        cleaned = clean_league_type_scoring(
            super().clean(), instance=self.instance, add_error=self.add_error
        )
        # Tables are a soccer notion.
        if cleaned.get("league_type") != League.Type.SOCCER:
            cleaned["table_type"] = ""
        # Hours equal to the tournament's are the same as none: store none, so the league keeps
        # following the tournament.
        window = self.tournament_window
        if (
            window is not None
            and cleaned.get("day_starts_at") == window.starts_at
            and cleaned.get("day_ends_at") == window.ends_at
        ):
            cleaned["day_starts_at"] = cleaned["day_ends_at"] = None
        return cleaned

    def save(self, commit=True):
        with transaction.atomic():
            creating = self.instance._state.adding
            league = super().save(commit=commit)
            if commit:
                self.save_schedule_overrides(league)
                if league.league_type == League.Type.RESCUE and (
                    creating or "document_deadline" in self.changed_data
                ):
                    LeagueDocumentDefaults.objects.update_or_create(
                        league=league, defaults={"deadline": self.cleaned_data["document_deadline"]}
                    )
        return league

    @staticmethod
    def _override_minutes(value):
        if value is None:
            return None
        return max(1, round(value.total_seconds() / 60))

    def save_schedule_overrides(self, league):
        if league.league_type != League.Type.SOCCER:
            return
        minutes = self.cleaned_data.get("match_duration_minutes")
        stored = getattr(getattr(league, "schedule_overrides", None), "match_duration", None)
        if stored is not None and minutes == self._override_minutes(stored):
            duration = stored
        elif minutes == self.inherited_minutes:
            duration = None  # the tournament's slot length, shown filled in: no override
        else:
            duration = None if minutes is None else datetime.timedelta(minutes=minutes)
        anchor = self.cleaned_data.get("grid_anchor")
        stored_anchor = getattr(getattr(league, "schedule_overrides", None), "grid_anchor", None)
        if anchor == self.inherited_anchor and anchor != stored_anchor:
            anchor = None
        set_league_overrides(league, match_duration=duration, grid_anchor=anchor)

    def clean_abbrev(self):
        abbrev = self.cleaned_data["abbrev"].upper()
        if not re.fullmatch(r"[A-Z0-9]+", abbrev):
            raise forms.ValidationError("Use uppercase letters and digits only.")
        return abbrev


def set_league_overrides(league, **values):
    """Write the league's soccer overrides, dropping the row once nothing is overridden.

    Saves instance by instance so each change reaches the audit log.
    """
    override = LeagueScheduleOverrides.objects.filter(league=league).first()
    if override is None:
        if all(value is None for value in values.values()):
            return
        override = LeagueScheduleOverrides(league=league)
    changed = False
    for name, value in values.items():
        if getattr(override, name) != value:
            setattr(override, name, value)
            changed = True
    if all(getattr(override, name) is None for name in ("match_duration", "grid_anchor")):
        if override.pk:
            override.delete()
    elif changed:
        override.save()
