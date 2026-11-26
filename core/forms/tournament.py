import datetime
import json
import re

from django import forms
from django.conf import settings
from django.db import transaction
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from core import field_types, setup_templates
from core.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.forms import RegionPickerMixin, TimezoneField
from core.forms.team import PinnedParentUniqueMixin
from core.models import (
    SOCCER_GOAL_DIFF_CAP_DEFAULT,
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    TIEBREAK_CRITERIA,
    TIEBREAK_ORDER_DEFAULT,
    League,
    OrganizerRequest,
    Stage,
    StageEntry,
    Team,
    Tournament,
    validate_tiebreak_order,
)
from core.people import permission_role, role_names
from core.regions import timezone_aliases
from core.roles import ROLES, SPORTS_ORDERED
from core.scopes import tournaments_editable_by
from core.widgets import PickList
from rescue.models import RescueLeagueConfig
from soccer.models import _SOCCER_TYPE_FIELD as _STAGE_TYPE_CONFIG_FIELD
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_SINGLE_ROUND,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    LeagueScheduleOverrides,
    ScheduleTemplate,
    SoccerStageConfig,
    knockout_choice_for,
    knockout_choices,
    max_rounds_for,
    parse_knockout_choice,
    plays_third_place,
)

_DAY_WINDOW_WIDGETS = {
    "day_starts_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    "day_ends_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
}
_DAY_WINDOW_LABELS = {
    "day_starts_at": "Hours: from",
    "day_ends_at": "Hours: to",
}
_DAY_WINDOW_HELP = {
    "day_starts_at": (
        "The same hours apply to every day of the tournament; different hours per day are not "
        "supported. To block time on one day, add an Avoid calendar item to the calendar."
    ),
    "day_ends_at": (
        "The same on every day. Set both times or neither. To block time on one day, add a "
        "Avoid calendar item to the calendar."
    ),
}
# The first and last day: plain date inputs, which ``js/date_range.js`` pairs with a small month
# calendar to click the range in (S3). Without the script they are just date inputs.
_DATE_RANGE_START = forms.DateInput(attrs={"type": "date", "data-date-range": "start"})
_DATE_RANGE_END = forms.DateInput(attrs={"type": "date", "data-date-range": "end"})


# The settings every tournament has, in the order they are shown (P-S3). Create and edit show
# the same ones: edit leaves out "Start from" and the region, which only make sense at creation.
_SETTINGS_SECTIONS = (
    (
        "Basics",
        (
            "name",
            "slug",
            "region",
            "start_date",
            "end_date",
            "day_starts_at",
            "day_ends_at",
            "timezone",
            "description",
        ),
    ),
    ("Start from", ("start_from", "copy_from")),
    (
        "Setup options",
        (
            "is_public",
            "default_roles",
            "default_roles_for_self_added",
        ),
    ),
    ("People", ("people_source", "slot_manager_season")),
)
_SETTINGS_FIELDS = [
    "name",
    "slug",
    "start_date",
    "end_date",
    "day_starts_at",
    "day_ends_at",
    "timezone",
    "description",
    "is_public",
    "default_roles_for_self_added",
    "people_source",
    "slot_manager_season",
]
# The setup options are the choices people make when setting up a tournament; each shows
# whether it is still at the state it starts in (WZ-06, SW3-1 variant 1). The four volunteer
# switches are not here: they live only under People (FU2-Q1 a).
SETUP_OPTION_NAMES = ("is_public", "default_roles_for_self_added")


#: The built-in roles a tournament may give by default: never a committee role (the referee
#: role has no permission set, so it is not among them either); those are only given by hand.
_DEFAULTABLE = [key for key, role in ROLES.items() if not role.committee]


def _default_role_choices(names: dict[str, str]) -> list:
    """The default-roles pick list: each built-in role that may be a default
    (:data:`_DEFAULTABLE`) by ``names``, grouped Rescue, OnStage, Soccer (VA-05)."""
    return [
        (sport.label, [(key, names[key]) for key in _DEFAULTABLE if ROLES[key].sport == sport])
        for sport in SPORTS_ORDERED
        if any(ROLES[key].sport == sport for key in _DEFAULTABLE)
    ]


class TournamentSettingsForm(forms.ModelForm):
    """The one set of tournament settings, shared by create and edit: the sections Basics (with
    the date-range calendar), Start from (create only) and Setup options, each with its default
    shown. ``sections`` is what ``tournament/_settings_fields.html`` lays out."""

    uses_date_range = True

    class Meta:
        model = Tournament
        fields = _SETTINGS_FIELDS
        widgets = {
            "start_date": _DATE_RANGE_START,
            "end_date": _DATE_RANGE_END,
            **_DAY_WINDOW_WIDGETS,
            "description": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {
            **_DAY_WINDOW_LABELS,
            "default_roles_for_self_added": (
                "Also apply to people who added themselves or were added by another volunteer"
            ),
        }
        help_texts = {
            **_DAY_WINDOW_HELP,
            "default_roles_for_self_added": (
                "For open sign-up and invites from other volunteers, once they exist. "
                "People you add yourself always get the default roles."
            ),
            "is_public": (
                "Public: anyone can view the schedule, standings and results "
                "without signing in. Private: visible only to you and members "
                "you add."
            ),
        }

    timezone = TimezoneField()
    default_roles = forms.MultipleChoiceField(
        label="Default roles for people added to this tournament",
        required=False,
        # Every role offered starts ticked; ``data-opt-default`` lets js/setup_options.js mark
        # each role "default" or "changed".
        widget=PickList(noun="roles selected", option_attrs={"data-opt-default": "1"}),
        # A new tournament's roles are named after their sets; an existing one's by their stored
        # names (__init__).
        choices=_default_role_choices({k: r.display_label for k, r in ROLES.items()}),
        help_text=(
            "Applies to every person added to this tournament by an organizer or by anyone else who "
            "may add people: the volunteer manager, its CSV import, the People pages, and when a "
            "referee's sign-in is linked. These roles come pre-ticked; whoever adds a person can "
            "untick any, and can only give roles they may grant. Organizer, the committee roles "
            "and Referee are never a default: they are given by hand."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only the roles offered: an older default list may still hold a committee role.
        self.initial["default_roles"] = (
            [
                role.permission
                for role in self.instance.default_roles.all()
                if role.permission in _DEFAULTABLE
            ]
            if self.instance.pk
            else list(_DEFAULTABLE)
        )
        if self.instance.pk and "default_roles" in self.fields:
            # Each role by the name it has here (organizers may rename the built-in ones).
            self.fields["default_roles"].choices = _default_role_choices(role_names(self.instance))
        if "people_source" in self.fields:
            # A form that does not send it (an older form, a script) keeps the stored source.
            self.fields["people_source"].required = False

    def clean_people_source(self):
        return self.cleaned_data.get("people_source") or self.instance.people_source

    @property
    def setup_option_rows(self):
        """The Setup options section as rows for ``tournament/_settings_fields.html``:
        ``{"field": bound field, "default": start state or None, "is_roles": bool}``."""
        defaults = self.option_defaults
        return [
            {
                "field": self[name],
                "default": defaults.get(name),
                "is_roles": name == "default_roles",
            }
            for name in dict(_SETTINGS_SECTIONS)["Setup options"]
            if name in self.fields
        ]

    @property
    def option_defaults(self):
        """The state each setup option starts in: ``{field name: True / False}`` (the model
        defaults), for the "default" / "changed" markers."""
        return {name: Tournament._meta.get_field(name).default for name in SETUP_OPTION_NAMES}

    def _save_m2m(self):
        # ModelForm runs this after the tournament is saved, with ``commit`` or by save_m2m().
        super()._save_m2m()
        # The checklist shows the permission roles; a default custom role stays (the referee
        # role is never a default).
        tournament, chosen = self.instance, set(self.cleaned_data["default_roles"])
        kept = [
            role
            for role in tournament.default_roles.all()
            if not role.permission and not role.is_referee
        ]
        tournament.default_roles.set(
            [*kept, *(permission_role(tournament, key) for key in ROLES if key in chosen)]
        )

    @property
    def sections(self):
        """``[(title, [bound fields])]`` of the settings this form has, in display order."""
        out = []
        for title, names in _SETTINGS_SECTIONS:
            fields = [self[name] for name in names if name in self.fields]
            if fields:
                out.append((title, fields))
        return out


class TournamentCreateForm(RegionPickerMixin, TournamentSettingsForm):
    """``user`` scopes the region picker; ``clean_region`` re-checks a tampered choice."""

    class Meta(TournamentSettingsForm.Meta):
        fields = ["region", *_SETTINGS_FIELDS]

    start_from = forms.ChoiceField(
        label="Start from",
        required=False,
        help_text=(
            "A template fills in the hours, the slot length and the other defaults you "
            "would otherwise set by hand; you can change everything afterwards."
        ),
    )

    copy_from = forms.ChoiceField(
        label="Copy the setup of",
        required=False,
        help_text=(
            "Leagues, fields, Avoid calendar items, stage plans and checklists of an earlier tournament "
            "you run, shifted onto the new dates. Teams, referees, people and results are never "
            "copied. This replaces the template above."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = tournaments_editable_by(self._user).order_by("-start_date", "name")
        self.fields["copy_from"].choices = [
            ("", "No, start fresh"),
            *[(t.slug, f"{t.name} ({t.start_date:%Y-%m-%d})") for t in sources],
        ]
        templates = setup_templates.available()
        self.fields["start_from"].choices = [
            ("", "Nothing (an empty tournament)"),
            *[(t.key, t.label) for t in templates],
        ]
        if not self.is_bound:
            self.fields["start_from"].initial = setup_templates.DEFAULT_KEY
            # The one default playing time is shown filled in: a suggestion that applies when
            # the host leaves it alone (LF-03), and one the host types over wins.
            self.initial.setdefault("day_starts_at", DEFAULT_DAY_START)
            self.initial.setdefault("day_ends_at", DEFAULT_DAY_END)
        # Hooks for js/tournament_create.js. The browser-timezone default is
        # fresh-form only, so a re-render keeps the zone the user picked.
        self.fields["slug"].widget.attrs["data-slugify-from"] = "name"
        if not self.is_bound and not self.initial.get("timezone"):
            tz = self.fields["timezone"]
            tz.widget.attrs["data-browser-timezone-default"] = ""
            # Legacy names browsers still report (Asia/Calcutta) that the list lacks.
            aliases = timezone_aliases(value for value, _ in tz.choices)
            if aliases:
                tz.widget.attrs["data-timezone-aliases"] = json.dumps(aliases)


class OrganizerRequestForm(forms.ModelForm):
    """Any region may be requested; the requester is set by the view."""

    class Meta:
        model = OrganizerRequest
        fields = [
            "region",
            "name",
            "slug",
            "start_date",
            "end_date",
            "timezone",
            "description",
            "message",
        ]
        labels = {"name": "Tournament name", "message": "Message to the region admins"}
        help_texts = {"slug": "Short web address for the tournament, e.g. german-open-2026."}
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
            "message": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = TimezoneField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Without this the select opens on the alphabetically first zone (Africa/Abidjan).
        self.fields["timezone"].initial = settings.TIME_ZONE

    def clean_slug(self):
        # Re-checked on approval; this catches the common clash early.
        slug = self.cleaned_data["slug"]
        if Tournament.objects.filter(slug=slug).exists():
            raise forms.ValidationError("A tournament with this slug already exists.")
        return slug


class TournamentUpdateForm(TournamentSettingsForm):
    """Edit form: the same settings as create. `region` is not editable (transfers are
    site-admin only), and there is no "Start from"."""

    class Meta(TournamentSettingsForm.Meta):
        fields = _SETTINGS_FIELDS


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


class LeagueForm(forms.ModelForm):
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
        super().__init__(*args, **kwargs)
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
            league = super().save(commit=commit)
            if commit:
                self.save_schedule_overrides(league)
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


_STAGE_TYPE_CHOICES = [
    (STAGE_TYPE_ROUND_ROBIN, "Round-robin"),
    (STAGE_TYPE_SWISS, "Swiss"),
    (STAGE_TYPE_SINGLE_ELIM, "Single elimination"),
]

# Suggested stage names, used while the host hasn't typed one.
_STAGE_DEFAULT_NAMES = {
    STAGE_TYPE_ROUND_ROBIN: "Group stage",
    STAGE_TYPE_SWISS: "Swiss",
    STAGE_TYPE_SINGLE_ELIM: "Knockout",
}


class StageForm(forms.ModelForm):
    """Stage name + type, plus the type's value on the one-to-one ``SoccerStageConfig``.

    ``league`` / ``order`` / ``league_app`` are set by the view and ``status`` by
    the fixture pipeline. Only the config field matching ``stage_type`` is
    required; ``save()`` writes it and nulls the other two. On create, a blank
    ``name`` falls back to the type's suggested name.
    """

    stage_type = forms.ChoiceField(
        choices=_STAGE_TYPE_CHOICES,
        widget=forms.Select(attrs={"data-stage-type-select": ""}),
    )
    rr_legs = forms.TypedChoiceField(
        choices=SoccerStageConfig.RRLegs.choices,
        coerce=int,
        required=False,
        label="Round-robin legs",
        help_text="How many times each pair plays: single (1) or double (2).",
    )
    swiss_rounds = forms.IntegerField(
        min_value=1,
        # PositiveIntegerField's max: an oversized value is a form error, not a DB overflow.
        max_value=2_147_483_647,
        required=False,
        label="Swiss rounds",
        help_text="Total number of Swiss rounds to run.",
    )
    auto_pair_next_round = forms.BooleanField(
        required=False,
        label="Pair the next round automatically when all results are in",
        help_text=(
            "Off by default. When on, the next Swiss round is paired as soon as the last "
            "result of a round is saved, up to the rounds planned. Scheduling and publishing "
            "stay with you."
        ),
    )
    # Holds a bracket size ("4") or a format name; ``clean`` turns it into the stored pair.
    se_bracket_size = forms.ChoiceField(
        choices=knockout_choices(),
        required=False,
        label="Knockout starts with",
        help_text=(
            "What the stage plays. A bracket plays through to the final and byes fill any gap; "
            "Semi-finals, Quarter-finals and Round of 16 play that round only and take exactly "
            "that many teams. A page playoff takes 3 teams, or 4 with a third-place match."
        ),
    )
    third_place_match = forms.BooleanField(
        required=False,
        label="Play a third-place match",
        help_text=(
            "The two semi-final losers play for third place. On a Final stage this plays a final "
            "and a small final: the stage takes the 2 winners and the 2 losers of the "
            "semi-finals before it."
        ),
    )

    referees_per_match = forms.IntegerField(
        min_value=0,
        max_value=5,
        required=False,
        label="Minimum referees per match",
        help_text="Blank uses the tournament's schedule setting.",
    )
    referees_per_match_max = forms.IntegerField(
        min_value=0,
        max_value=5,
        required=False,
        label="Maximum referees per match",
        help_text="The referee planner gives a match no more than this many (at most 5). "
        "Blank uses the tournament's setting.",
    )
    seed_source_stage = forms.ModelChoiceField(
        queryset=Stage.objects.none(),
        required=False,
        empty_label="Entered by hand",
        label="Teams come from",
        help_text="An earlier stage whose standings seed this one. Advance takes its top teams.",
    )
    takes_left_out = forms.BooleanField(
        required=False,
        label="Takes the teams the stage before left out",
        help_text=(
            "A consolation stage: it takes the next places of that stage's standings, after the "
            "places an earlier stage takes from it. Without the tick a knockout takes the top "
            "teams for its size, and any other stage takes every team."
        ),
    )

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._set_up_feeds()
        self._set_up_source(league)
        name = self.fields["name"]
        name.help_text = (
            "A stage is one phase of the league, such as Swiss or knockout; "
            "its rounds are created inside it."
        )
        if self.instance.pk is None:
            # Suggest a name on create only; an edit keeps the stored name required.
            name.required = False
            # stage_config_toggle.js swaps the suggestion while the name is untouched;
            # a re-rendered (bound) form shows the host's submitted name, so no swap.
            if not self.is_bound:
                name.widget.attrs["data-stage-name-defaults"] = json.dumps(_STAGE_DEFAULT_NAMES)
            stage_type = self.initial.get("stage_type", _STAGE_TYPE_CHOICES[0][0])
            if stage_type:
                self.initial.setdefault("name", _STAGE_DEFAULT_NAMES[stage_type])
            else:
                # Nothing is suggested after a final: the host chooses the type.
                self.fields["stage_type"].choices = [("", "Choose a type"), *_STAGE_TYPE_CHOICES]
        if self.is_bound:
            # Drop the other types' values (stale JS-hidden inputs) before field
            # validation, or an invalid one would block a submit on a hidden field.
            keep = _STAGE_TYPE_CONFIG_FIELD.get(self.data.get(self.add_prefix("stage_type")))
            self.data = self.data.copy()
            for name in _STAGE_TYPE_CONFIG_FIELD.values():
                if name != keep:
                    self.data.pop(self.add_prefix(name), None)
        config = getattr(self.instance, "soccer_config", None)
        if config is not None:
            for name in _STAGE_TYPE_CONFIG_FIELD.values():
                if getattr(config, name) is not None:
                    self.initial.setdefault(name, getattr(config, name))
            self.initial["third_place_match"] = (
                plays_third_place(config)
                if config.se_bracket_size is not None
                else config.third_place_match
            )
            self.initial["auto_pair_next_round"] = config.auto_pair_next_round
            if config.se_bracket_size is not None:
                self.initial["se_bracket_size"] = knockout_choice_for(config)
            self.initial.setdefault("referees_per_match", config.referees_per_match)
            self.initial.setdefault("referees_per_match_max", config.referees_per_match_max)
        if self.instance.pk is not None and self.instance.matches.exists():
            # The bracket was generated with this value; changing it needs an unfreeze.
            third = self.fields["third_place_match"]
            third.disabled = True
            # Marks the lock for stage_config_toggle.js, which re-enables inputs it shows.
            third.widget.attrs["data-locked"] = "true"
            third.help_text = "Fixtures exist; unlock the team list to change."

    def _set_up_feeds(self):
        """The stages that take their teams from this one, and the cut they take (read-only).

        The cut is stored on this stage's config (one value, read by standings and Advance),
        but edited only on the receiving stage's form.
        """
        self.feeds = []
        self.cut = None
        if self.instance.pk is None:
            return
        self.feeds = list(
            Stage.objects.filter(soccer_config__seed_source_stage=self.instance).order_by("order")
        )
        config = getattr(self.instance, "soccer_config", None)
        from soccer.intake import cut_for

        self.cut = cut_for(self.instance) if config is not None else None

    def _set_up_source(self, league):
        """ "Teams come from [earlier stage], top N": only when the league has an earlier stage."""
        league = league or getattr(self.instance, "league", None)
        candidates = Stage.objects.none()
        if league is not None and league.pk:
            candidates = league.stages.filter(league_app="soccer").order_by("order")
            if self.instance.pk is not None:
                candidates = candidates.filter(order__lt=self.instance.order)
        if not candidates.exists():
            del self.fields["seed_source_stage"], self.fields["takes_left_out"]
            return
        self.fields["seed_source_stage"].queryset = candidates
        config = getattr(self.instance, "soccer_config", None)
        source = config.seed_source_stage if config is not None else None
        if source is not None:
            self.initial.setdefault("seed_source_stage", source.pk)
            self.initial.setdefault("takes_left_out", config.takes_left_out)
        if self.instance.pk is not None and self.instance.matches.exists():
            # Seeded from this source already: changing it needs an unfreeze.
            for name in ("seed_source_stage", "takes_left_out"):
                self.fields[name].disabled = True
            self.fields[
                "seed_source_stage"
            ].help_text = "Fixtures exist; unlock the team list to change."

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("takes_left_out") and not self._effective_source(cleaned):
            self.add_error("takes_left_out", "Choose the stage the teams come from first.")
        if (
            self.instance.pk is None
            and not cleaned.get("name")
            and cleaned.get("stage_type") in _STAGE_DEFAULT_NAMES
        ):
            cleaned["name"] = _STAGE_DEFAULT_NAMES[cleaned["stage_type"]]
        field = _STAGE_TYPE_CONFIG_FIELD.get(cleaned.get("stage_type"))
        # A field that failed its own validation is absent from cleaned_data;
        # don't stack a misleading "required" error on top.
        if not field or field in self.errors:
            return cleaned
        least, most = cleaned.get("referees_per_match"), cleaned.get("referees_per_match_max")
        if least is not None and most is not None and most < least:
            self.add_error("referees_per_match_max", "The maximum cannot be below the minimum.")
        if cleaned.get(field) in (None, ""):
            self.add_error(field, "This field is required for this stage type.")
        elif field == "swiss_rounds":
            self._check_swiss_rounds_feasible(cleaned[field])
        elif field == "se_bracket_size":
            knockout_format, size = parse_knockout_choice(
                cleaned[field], third_place_match=cleaned.get("third_place_match")
            )
            cleaned["knockout_format"], cleaned[field] = knockout_format, size
            if knockout_format == KNOCKOUT_FINAL_THIRD:
                cleaned["third_place_match"] = True  # the format is a final plus a third place
            elif knockout_format == KNOCKOUT_SINGLE_ROUND:
                cleaned["third_place_match"] = False  # one round, nothing else
        return cleaned

    def check_entry_count(self, entry_count):
        """Check Swiss rounds for a new stage the view fills with ``entry_count`` teams.

        Called by the view under its lock, after ``is_valid()``; returns whether the
        form is still valid.
        """
        rounds = self.cleaned_data.get("swiss_rounds")
        if self.cleaned_data.get("stage_type") == STAGE_TYPE_SWISS and rounds is not None:
            self._check_swiss_rounds_feasible(rounds, entry_count)
        return not self.errors

    def _check_swiss_rounds_feasible(self, swiss_rounds, n=None):
        # Only checkable once the stage has >= 2 active entries; before that the
        # fixture generator is the gate, as in SoccerStageConfig.clean(). A new
        # stage has none unless the view passes the count it will enter.
        if n is None:
            if self.instance.pk is None:
                return
            n = self.instance.entries.filter(status=StageEntry.Status.ACTIVE).count()
        if n >= 2 and swiss_rounds > max_rounds_for(n):
            self.add_error(
                "swiss_rounds",
                forms.ValidationError(
                    "A Swiss stage with %(n)s teams admits at most %(r_max)s "
                    "rounds before rematches become forced.",
                    params={"n": n, "r_max": max_rounds_for(n)},
                ),
            )

    def save(self, commit=True):
        with transaction.atomic():
            stage = super().save(commit=commit)
            if commit:
                self._save_config(stage)
        return stage

    def _save_config(self, stage):
        # update_or_create rather than the cached reverse relation: a concurrent
        # request may have created the row since __init__ read it. Seeding
        # fields stay out of ``defaults`` so a type edit keeps them.
        defaults = dict.fromkeys(_STAGE_TYPE_CONFIG_FIELD.values())
        field_name = _STAGE_TYPE_CONFIG_FIELD[stage.stage_type]
        defaults[field_name] = self.cleaned_data[field_name]
        defaults["knockout_format"] = KNOCKOUT_BRACKET
        defaults["auto_pair_next_round"] = bool(
            stage.stage_type == STAGE_TYPE_SWISS and self.cleaned_data.get("auto_pair_next_round")
        )
        if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
            defaults["knockout_format"] = self.cleaned_data["knockout_format"]
            defaults["third_place_match"] = self.cleaned_data["third_place_match"]
        # A form that lacks the staffing inputs (a stale tab) must not blank them.
        for name in ("referees_per_match", "referees_per_match_max"):
            if self.add_prefix(name) in self.data:
                defaults[name] = self.cleaned_data.get(name)
        if self._posted("seed_source_stage") and not self.fields["seed_source_stage"].disabled:
            # An unposted field keeps the stored source; an empty one clears it.
            defaults["seed_source_stage"] = self.cleaned_data.get("seed_source_stage")
        # The places this stage takes are derived (BRK-1 a) and stored on this (receiving) stage.
        if "takes_left_out" in self.fields and not self.fields["takes_left_out"].disabled:
            defaults["takes_left_out"] = bool(self.cleaned_data.get("takes_left_out"))
            places = self.derived_places(stage)
            if places is not None:
                defaults["takes_from_place"], defaults["takes_to_place"] = places
        if "seed_source_stage" in defaults and defaults["seed_source_stage"] is None:
            defaults.update(takes_to_place=None, takes_from_place=1, takes_left_out=False)
        SoccerStageConfig.objects.update_or_create(stage=stage, defaults=defaults)

    def derived_places(self, stage=None):
        """``(first, last)`` this stage takes from its source, derived from the knockout size
        and the "left out" tick; ``None`` for a stage that keeps what it has (not a knockout,
        not ticked, or without a source)."""
        from soccer.intake import derive_places, earlier_cut

        cleaned = self.cleaned_data
        source = self._effective_source(cleaned)
        if source is None:
            return None
        left_out = bool(cleaned.get("takes_left_out"))
        knockout = cleaned.get("stage_type") == STAGE_TYPE_SINGLE_ELIM
        if not knockout and not left_out:
            return None
        size = cleaned.get("se_bracket_size") if knockout else None
        target = stage if stage is not None else self.instance
        return derive_places(size=size, left_out=left_out, earlier_to=earlier_cut(target, source))

    def _effective_source(self, cleaned):
        """The chosen source, or the stored one when the field was not posted."""
        if "seed_source_stage" not in self.fields:
            return None
        if self._posted("seed_source_stage") or self.fields["seed_source_stage"].disabled:
            return cleaned.get("seed_source_stage")
        config = getattr(self.instance, "soccer_config", None)
        return config.seed_source_stage if config is not None else None

    def _posted(self, name) -> bool:
        return name in self.fields and self.add_prefix(name) in self.data


class StageEntryForm(PinnedParentUniqueMixin, forms.ModelForm):
    """One StageEntry on the required ``stage``; ``team`` is fixed once the entry exists."""

    pinned_field = "stage"

    class Meta:
        model = StageEntry
        fields = ["team", "group", "seed"]

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.stage = stage
        if self.instance.pk is not None:
            # Dropped (not disabled) so a tampered POST cannot swap the team.
            del self.fields["team"]
        else:
            self.fields["team"].queryset = (
                Team.objects.filter(league=stage.league)
                .exclude(stage_entries__stage=stage)
                .order_by("name")
            )


def blank_if_none(value) -> str:
    return "" if value is None else str(value)


class StageEntryBulkForm(forms.ModelForm):
    """Inline group / seed of one entry (#374).

    ``orig_group`` / ``orig_seed`` carry the values the page was rendered with, so
    the view can tell "the host changed this" from "someone else changed it meanwhile".
    """

    orig_group = forms.CharField(required=False, widget=forms.HiddenInput)
    orig_seed = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = StageEntry
        fields = ["group", "seed"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        self.initial.setdefault("orig_group", blank_if_none(instance.group))
        self.initial.setdefault("orig_seed", blank_if_none(instance.seed))
        name = instance.team.name if instance.team_id else "entry"
        for field_name, label in (("group", "Group"), ("seed", "Seed")):
            widget = self.fields[field_name].widget
            widget.attrs.update(
                {"min": 0, "class": "form-control form-control-sm", "form": "bulk-form"}
            )
            widget.attrs["aria-label"] = f"{label} for {name}"
            self.fields[field_name].label = f"{label} ({name})"
        for field_name in ("orig_group", "orig_seed"):
            self.fields[field_name].widget.attrs["form"] = "bulk-form"

    conflict = False

    def _flag_invalid(self, names):
        """Mark the inputs ``is-invalid`` and point them at their (visually hidden) message."""
        for name in names:
            widget = self.fields[name].widget
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} is-invalid".strip()
            widget.attrs["aria-invalid"] = "true"
            widget.attrs["aria-describedby"] = f"{self[name].auto_id}_errors"

    def full_clean(self):
        super().full_clean()
        if self.is_bound:
            self._flag_invalid([name for name in ("group", "seed") if name in self.errors])

    def mark_conflict(self):
        """Highlight a row someone else changed since the page was rendered."""
        self.conflict = True
        self._flag_invalid(("group", "seed"))

    def changed_fields(self) -> list[str]:
        """The fields the host edited: submitted value differs from the rendered original."""
        return [
            name
            for name in ("group", "seed")
            if blank_if_none(self.cleaned_data.get(name))
            != (self.cleaned_data.get(f"orig_{name}") or "").strip()
        ]


class _BaseStageEntryBulkFormSet(forms.BaseModelFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        # The inputs sit in the team table, outside the one <form id="bulk-form">.
        form.fields["id"].widget.attrs["form"] = "bulk-form"


StageEntryBulkFormSet = forms.modelformset_factory(
    StageEntry,
    form=StageEntryBulkForm,
    formset=_BaseStageEntryBulkFormSet,
    extra=0,
    can_delete=False,
)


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


class ScheduleTemplateForm(forms.ModelForm):
    """Edits the tournament's existing template (created by signal) in whole minutes."""

    default_match_duration_minutes = forms.IntegerField(
        min_value=1,
        label="Default slot length (minutes)",
        help_text=(
            "The time each match reserves on its field, including setup, half-time and a buffer. "
            "Applied to matches with no slot length of their own; also drives referee "
            "availability checks and automatic scheduling."
        ),
    )
    default_period_duration_minutes = forms.IntegerField(
        min_value=1,
        label="Period duration (minutes)",
        help_text=(
            "Length of one referee-app play period; a match runs two of "
            "these plus a half-time break in between."
        ),
    )
    default_half_time_duration_minutes = forms.IntegerField(
        min_value=0,
        label="Half-time duration (minutes)",
        help_text="Referee-app break between the two periods.",
    )
    grid_anchor = forms.TimeField(
        required=False,
        label="Grid start (all leagues)",
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        help_text=(
            "When the first slot of each playing day starts; later slots follow every slot "
            "length. Blank: the earliest opening of a field the league can use that day. "
            "A league can have its own start."
        ),
    )
    apply_grid_anchor_to_leagues = forms.BooleanField(
        required=False,
        label="Set this start on every soccer league now",
        help_text="Replaces any league-specific start, so all leagues share one grid.",
    )
    # An unchecked box is absent from a POST, so a stale tab without the conflict-rule
    # checkboxes would read as "all off". The marker says the checkboxes were on the page.
    conflict_rules_shown = forms.CharField(required=False, widget=forms.HiddenInput, initial="1")
    DURATION_FIELDS = {
        "default_match_duration": "default_match_duration_minutes",
        "default_period_duration": "default_period_duration_minutes",
        "default_half_time_duration": "default_half_time_duration_minutes",
    }

    #: The "Warnings" section of the page, in order (``templates/tournament/schedule_settings.html``).
    WARNING_LABELS = {
        "rest_threshold_minutes": "Minimum rest before match (minutes)",
        "transition_minutes": "Transition between a team's other items",
    }

    CONFLICT_RULE_FIELDS = (
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
    )

    field_order = [
        "default_match_duration_minutes",
        "default_period_duration_minutes",
        "default_half_time_duration_minutes",
        "grid_anchor",
        "apply_grid_anchor_to_leagues",
        "referees_per_match",
        "rest_threshold_minutes",
        "transition_minutes",
        "referees_per_match_max",
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
        "rest_suggest_candidates",
        "rest_spread_evenly",
        "rest_prefer_low_stakes",
        "autoplace_enabled",
        "conflict_rules_shown",
    ]

    class Meta:
        model = ScheduleTemplate
        fields = [
            "grid_anchor",
            "referees_per_match",
            "rest_threshold_minutes",
            "transition_minutes",
            "referees_per_match_max",
            "conflict_rule_recorded",
            "conflict_rule_organization",
            "conflict_rule_region",
            "rest_suggest_candidates",
            "rest_spread_evenly",
            "rest_prefer_low_stakes",
            "autoplace_enabled",
        ]
        labels = {"rest_threshold_minutes": "Minimum rest before match (minutes)"}
        help_texts = {
            "rest_threshold_minutes": (
                "The shortest time a team gets between the end of one match and the start of its "
                "next. Schedule automatically keeps to it. Placing a match closer by hand gives a "
                "warning that you can override. The same time warns when a match is moved or "
                "published to start sooner than this from now. 0 turns the warnings off."
            ),
            "autoplace_enabled": (
                "When on, automatic scheduling may schedule this tournament's "
                "matches. Turn off to schedule every match manually."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Preserve settings when an older form omits the newly added referee count.
        if self.is_bound and "referees_per_match" not in self.data:
            self.data = self.data.copy()
            self.data["referees_per_match"] = self.instance.referees_per_match
        if self.is_bound and "conflict_rules_shown" not in self.data:
            self.data = self.data.copy()
            for name in self.CONFLICT_RULE_FIELDS:
                if getattr(self.instance, name):
                    self.data[name] = "on"
                else:
                    self.data.pop(name, None)
        if self.is_bound and "referees_per_match_max" not in self.data:
            self.data = self.data.copy()
            if self.instance.referees_per_match_max is not None:
                self.data["referees_per_match_max"] = self.instance.referees_per_match_max
        for name in ("rest_threshold_minutes", "transition_minutes"):
            if self.is_bound and name not in self.data:
                self.data = self.data.copy()
                self.data[name] = getattr(self.instance, name)
        for attr, name in self.DURATION_FIELDS.items():
            self.fields[name].initial = self._stored_minutes(attr)
        # Labels live here, not on the model: a verbose_name change would make a migration.
        for name, label in self.WARNING_LABELS.items():
            self.fields[name].label = label

    def _stored_minutes(self, attr):
        return round(getattr(self.instance, attr).total_seconds() / 60)

    def _duration(self, attr):
        """The stored value while its minute input is untouched, so sub-minute values survive."""
        minutes = self.cleaned_data[self.DURATION_FIELDS[attr]]
        if minutes == self._stored_minutes(attr):
            return getattr(self.instance, attr)
        return datetime.timedelta(minutes=minutes)

    def clean(self):
        # The DB enforces slot >= 2 * period + half_time and a model ``clean`` does not
        # run for these non-model fields, so mirror it for a friendly error.
        cleaned = super().clean()
        least, most = cleaned.get("referees_per_match"), cleaned.get("referees_per_match_max")
        if least is not None and most is not None and most < least:
            self.add_error("referees_per_match_max", "The maximum cannot be below the minimum.")
        if all(cleaned.get(name) is not None for name in self.DURATION_FIELDS.values()):
            slot = self._duration("default_match_duration")
            period = self._duration("default_period_duration")
            half_time = self._duration("default_half_time_duration")
            live_clock = 2 * period + half_time
            if slot < live_clock:
                raise forms.ValidationError(
                    f"Match slot ({slot.total_seconds() / 60:g} min) must fit the live play "
                    f"clock: 2 periods + half-time = {live_clock.total_seconds() / 60:g} min."
                )
        return cleaned

    def save(self, commit=True):
        for attr in self.DURATION_FIELDS:
            setattr(self.instance, attr, self._duration(attr))
        if not commit:
            return super().save(commit=False)
        with transaction.atomic():
            template = super().save(commit=True)
            if self.cleaned_data.get("apply_grid_anchor_to_leagues"):
                leagues = League.objects.filter(
                    tournament=template.tournament, league_type=League.Type.SOCCER
                )
                for league in leagues:
                    set_league_overrides(league, grid_anchor=template.grid_anchor)
        return template
