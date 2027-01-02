from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop, pgettext_lazy

from core.calendar.hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.concurrency import ModelForm
from core.forms import RegionPickerMixin, TimezoneField, suggested_region_timezones
from core.i18n import choice
from core.models import OrganizerRequest, Tournament
from core.people.names import shown_role_name
from core.people.role_tokens import role_names
from core.people.service import permission_role
from core.regions import timezone_aliases
from core.roles import ROLES, SPORTS_ORDERED
from core.scopes import tournaments_editable_by
from core.setup import setup_templates
from core.web.widgets import PickList

_DAY_WINDOW_WIDGETS = {
    "day_starts_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    "day_ends_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
}
_DAY_WINDOW_LABELS = {
    "day_starts_at": _("Hours: from"),
    "day_ends_at": _("Hours: to"),
}
_DAY_WINDOW_HELP = {
    "day_starts_at": _(
        "The same hours every day; set both or neither. To block time on one day, add an "
        "Avoid item to the calendar."
    ),
    "day_ends_at": "",
}
# The first and last day: plain date inputs, which ``js/date_range.js`` pairs with a small month
# calendar to click the range in (S3). Without the script they are just date inputs.
_DATE_RANGE_START = forms.DateInput(attrs={"type": "date", "data-date-range": "start"})
_DATE_RANGE_END = forms.DateInput(attrs={"type": "date", "data-date-range": "end"})


# The settings every tournament has, in the order they are shown (P-S3). Create and edit show
# the same ones: edit leaves out "Start from" and the region, which only make sense at creation.
# The English title is also the section's key: the page translates it where it shows it.
_SETTINGS_SECTIONS = (
    (
        gettext_noop("Basics"),
        ("name", "slug", "region", "description", "main_language", "other_languages"),
    ),
    (
        gettext_noop("Dates and hours"),
        ("start_date", "end_date", "day_starts_at", "day_ends_at", "timezone", "goes_live_on"),
    ),
    (gettext_noop("Start from"), ("start_from", "copy_from")),
    (
        gettext_noop("Setup options"),
        ("is_public", "default_roles", "default_roles_for_self_added"),
    ),
    (gettext_noop("People"), ("people_source", "slot_manager_season")),
)
_SETTINGS_FIELDS = [
    "name",
    "slug",
    "start_date",
    "end_date",
    "goes_live_on",
    "day_starts_at",
    "day_ends_at",
    "timezone",
    "description",
    "main_language",
    "other_languages",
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


def _new_tournament_roles() -> list:
    """The same list for a new tournament, whose roles are named after their sets."""
    return _default_role_choices({k: shown_role_name(r.display_label) for k, r in ROLES.items()})


class TournamentSettingsForm(ModelForm):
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
            "goes_live_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            **_DAY_WINDOW_WIDGETS,
            "description": forms.Textarea(attrs={"rows": 3}),
            "people_source": PickList(single=True, label=_("People come from")),
        }
        labels = {
            **_DAY_WINDOW_LABELS,
            "name": _("Name"),
            "slug": _("Slug"),
            "start_date": _("Start date"),
            "end_date": _("End date"),
            "description": _("Description"),
            "people_source": _("People come from"),
            "goes_live_on": _("Go-live date for five-minute backups"),
            "is_public": _("Public tournament"),
            "default_roles_for_self_added": _(
                "Also for people who signed up or were invited by a volunteer"
            ),
        }
        help_texts = {
            **_DAY_WINDOW_HELP,
            "goes_live_on": _(
                "Optional. Choose a tournament day to request database backups every five minutes "
                "from the day before it through the day after the tournament. "
                "The server operator must enable the backup schedule."
            ),
            "slug": _(
                "Part of the tournament's web address. Changing it breaks links you already shared."
            ),
            "default_roles_for_self_added": _(
                "Open sign-up and invites from other volunteers. "
                "People you add yourself always get the default roles."
            ),
            "is_public": _(
                "Public: anyone can see the schedule, standings and results without signing in. "
                "Private: only the people linked to the tournament."
            ),
        }

    timezone = TimezoneField()
    main_language = forms.ChoiceField(
        label=_("Main language"),
        required=False,
        choices=choice.options,
        widget=PickList(single=True, label=_("Main language")),
        help_text=_(
            "The language you write role names, descriptions and the other texts for volunteers "
            "in. Changing it changes no text: what is written now counts as the new language."
        ),
    )
    other_languages = forms.MultipleChoiceField(
        label=_("Other languages"),
        required=False,
        choices=choice.options,
        widget=PickList(
            noun=pgettext_lazy("after a number", "languages selected"),
            empty=_("No other language"),
            codes=False,
        ),
        help_text=_(
            "Each of those texts can be translated into these. Texts in a language you remove "
            "are kept, and come back when you add it again."
        ),
    )
    # Only read when people come from the slot manager (``clean``); the settings page shows it
    # only then (static/js/reveal_when.js).
    slot_manager_season = forms.IntegerField(
        label=_("Slot manager season"),
        required=False,
        min_value=2000,
        max_value=2100,
        help_text=_("The season year in the slot manager, e.g. 2027. Optional."),
        widget=forms.NumberInput(attrs={"min": 2000, "max": 2100, "inputmode": "numeric"}),
    )
    default_roles = forms.MultipleChoiceField(
        label=_("Default roles for people added to this tournament"),
        required=False,
        # Every role offered starts ticked; ``data-opt-default`` lets js/setup_options.js mark
        # each role "default" or "changed".
        widget=PickList(
            noun=pgettext_lazy("after a number", "roles selected"),
            empty=_("No roles"),
            option_attrs={"data-opt-default": "1"},
        ),
        # An existing tournament's roles go by their stored names (__init__).
        choices=_new_tournament_roles,
        help_text=_(
            "Applies to every person added to this tournament. They come pre-ticked; whoever "
            "adds a person can untick any, and can only give roles they may grant. Organizer, "
            "the committee roles and Referee are never a default: they are given by hand."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not choice.options():
            del self.fields["main_language"], self.fields["other_languages"]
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
            self.fields["default_roles"].choices = _default_role_choices(
                {key: shown_role_name(name) for key, name in role_names(self.instance).items()}
            )
        if self.is_bound and "people_source" in self.fields:
            source = self["people_source"]
            if source.data in source.field.empty_values:
                # Older posts keep the stored source in the picker as well as when saving.
                self.data = self.data.copy()
                self.data[source.html_name] = self.instance.people_source

    def clean_main_language(self):
        return self.cleaned_data["main_language"] or self.instance.main_language

    def clean_other_languages(self):
        main = self.cleaned_data.get("main_language")
        return [code for code in self.cleaned_data["other_languages"] if code != main]

    def clean(self):
        cleaned = super().clean()
        live = cleaned.get("goes_live_on")
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if live and start and end and not start <= live <= end:
            self.add_error("goes_live_on", _("Choose a date during the tournament."))
        if "slot_manager_season" in self.fields and (
            cleaned.get("people_source") != Tournament.PeopleSource.SLOT_MANAGER
        ):
            # "Entered here" has no season: whatever was sent (the field is hidden then, or an
            # old form posts it) is ignored and the stored season stays for a later switch back.
            self.errors.pop("slot_manager_season", None)
            cleaned["slot_manager_season"] = self.instance.slot_manager_season
        return cleaned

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
        """``[(title, [bound fields])]`` of the settings this form has, in display order; the
        title is in English (``_SETTINGS_SECTIONS``)."""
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
        labels = {**TournamentSettingsForm.Meta.labels, "region": _("Region")}
        widgets = {
            **TournamentSettingsForm.Meta.widgets,
            "region": PickList(single=True, label=_("Region")),
        }

    start_from = forms.ChoiceField(
        label=_("Start from"),
        required=False,
        help_text=_(
            "A template fills in the hours, the slot length and the other defaults you "
            "would otherwise set by hand; you can change everything afterwards."
        ),
        widget=PickList(single=True, label=_("Start from")),
    )

    copy_from = forms.ChoiceField(
        label=_("Copy the setup of"),
        required=False,
        help_text=_(
            "Leagues, fields, Avoid calendar items, stage plans and checklists of an earlier tournament "
            "you run, shifted onto the new dates. Teams, referees, people and results are never "
            "copied. This replaces the template above."
        ),
        widget=PickList(single=True, label=_("Copy the setup of")),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = tournaments_editable_by(self._user).order_by("-start_date", "name")
        self.fields["copy_from"].choices = [
            ("", _("No, start fresh")),
            *[(t.slug, f"{t.name} ({t.start_date:%Y-%m-%d})") for t in sources],
        ]
        if choice.options():
            languages = _("The languages come from that tournament too.")
            self.fields["copy_from"].help_text = f"{self.fields['copy_from'].help_text} {languages}"
        templates = setup_templates.available()
        self.fields["start_from"].choices = [
            ("", _("Nothing (an empty tournament)")),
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
        if not self.is_bound:
            # Without JS, or a browser zone the list lacks, the untouched list saves this.
            self.fields["timezone"].initial = settings.TIME_ZONE
        self.timezone_aliases = None
        if not self.is_bound and not self.initial.get("timezone"):
            self.timezone_aliases = _timezone_aliases_for(self.fields["timezone"])


def _timezone_aliases_for(field):
    """Legacy names browsers still report (Asia/Calcutta) that the zone list lacks."""
    return timezone_aliases(zone for _, group in field.choices for zone, _ in group)


class OrganizerRequestForm(ModelForm):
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
        labels = {
            "region": _("Region"),
            "name": _("Tournament name"),
            "slug": _("Slug"),
            "start_date": _("Start date"),
            "end_date": _("End date"),
            "description": _("Description"),
            "message": _("Message to the region admins"),
        }
        help_texts = {"slug": _("Short web address for the tournament, e.g. german-open-2026.")}
        widgets = {
            "region": PickList(single=True, label=_("Region")),
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
            "message": forms.Textarea(attrs={"rows": 3}),
        }

    timezone = TimezoneField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Server default for no-JS or an unknown browser zone; js/tournament_create.js
        # overrides it on a fresh form only, so a re-render keeps the user's pick.
        self.fields["timezone"].initial = settings.TIME_ZONE
        self.timezone_aliases = (
            None if self.is_bound else _timezone_aliases_for(self.fields["timezone"])
        )
        self.region_timezones = suggested_region_timezones(self.fields["region"])

    def clean_slug(self):
        # Re-checked on approval; this catches the common clash early.
        slug = self.cleaned_data["slug"]
        if Tournament.objects.filter(slug=slug).exists():
            raise forms.ValidationError(_("A tournament with this slug already exists."))
        return slug


class TournamentUpdateForm(TournamentSettingsForm):
    """Edit form: the same settings as create. `region` is not editable (transfers are
    site-admin only), and there is no "Start from"."""

    class Meta(TournamentSettingsForm.Meta):
        fields = _SETTINGS_FIELDS
