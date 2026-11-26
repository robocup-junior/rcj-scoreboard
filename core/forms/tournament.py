import json

from django import forms
from django.conf import settings

from core.calendar.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.forms import RegionPickerMixin, TimezoneField
from core.models import OrganizerRequest, Tournament
from core.regions import timezone_aliases
from core.roles import ROLES, SPORTS_ORDERED
from core.scopes import tournaments_editable_by
from core.setup import setup_templates
from core.volunteers.default_roles import configured_keys
from core.web.widgets import PickList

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
]
# The setup options are the choices people make when setting up a tournament; each shows
# whether it is still at the state it starts in (WZ-06, SW3-1 variant 1). The four volunteer
# switches are not here: they live only on Volunteer Accounts (FU2-Q1 a).
SETUP_OPTION_NAMES = ("is_public", "default_roles_for_self_added")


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
        # Every role starts ticked ("default: all ticked, Host never"); ``data-opt-default`` lets
        # js/setup_options.js mark each role "default" or "changed".
        widget=PickList(noun="roles selected", option_attrs={"data-opt-default": "1"}),
        # Rescue, OnStage, Soccer (VA-05).
        choices=[
            (
                sport.label,
                [(key, role.display_label) for key, role in ROLES.items() if role.sport == sport],
            )
            for sport in SPORTS_ORDERED
            if any(role.sport == sport for role in ROLES.values())
        ],
        help_text=(
            "Applies to every person added to this tournament by an organizer or by anyone else who "
            "may add people: the volunteer manager, its CSV import, Volunteer Accounts, and when a "
            "referee's sign-in is linked. These roles come pre-ticked; whoever adds a person can "
            "untick any, and can only give roles they may grant. Organizer is never a default."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["default_roles"] = configured_keys(self.instance)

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

    def save(self, commit=True):
        # The checklist shows the roles given by default; the unticked ones are stored.
        chosen = set(self.cleaned_data["default_roles"])
        self.instance.default_roles_excluded = [key for key in ROLES if key not in chosen]
        return super().save(commit=commit)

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
