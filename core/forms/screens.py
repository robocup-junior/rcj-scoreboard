"""Forms of the Displays pages: displays (``ScreenConfig``), TV groups and TVs (``Screen``)."""

from django import forms
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.calendar.screen_setting import DEFAULT_PANELS, PANELS
from core.concurrency import ModelForm
from core.i18n import choice
from core.models import Screen, ScreenConfig, ScreenGroup
from core.web.widgets import PickGroup, PickList


class LeaguePicker(PickList):
    """Leagues grouped under their sport, one tick per sport; each box carries the league's
    code (``data-abbrev``), which the live preview puts in the TV's link."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        option["attrs"]["data-abbrev"] = getattr(getattr(value, "instance", None), "abbrev", "")
        return option


def _sport_group(league) -> PickGroup:
    return PickGroup(league.get_league_type_display())


class _TournamentForm(ModelForm):
    """Pins the row to ``tournament`` and refuses a name another row of it already has. Its
    choices are the leagues, displays and TV groups of ``scope``
    (``core.views.screens.ScreenScope``): those the caller may manage."""

    def __init__(self, *args, tournament, scope, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.scope = scope
        self.instance.tournament = tournament

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        taken = type(self.instance).objects.filter(tournament=self.tournament, name__iexact=name)
        if taken.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("This name is already taken. Try a different one."))
        return name

    def config_field(self, name):
        self.fields[name].queryset = self.scope.configs


def _config_picker():
    return PickList(noun=pgettext_lazy("after a number", "displays selected"), rows=8)


class ScreenConfigForm(_TournamentForm):
    panels = forms.MultipleChoiceField(
        label=_("Panels"),
        choices=PANELS,
        initial=list(DEFAULT_PANELS),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Tick at least one panel.")},
    )
    language = forms.ChoiceField(
        label=_("Language"),
        required=False,
        choices=lambda: [("", _("The browser's language")), *choice.options()],
        widget=PickList(single=True),
        help_text=_("Pick one to show this display in it on every TV and to every visitor."),
    )

    class Meta:
        model = ScreenConfig
        fields = [
            "name",
            "leagues",
            "mode",
            "panels",
            "seconds",
            "per_location",
            "results_per_location",
            "standings_top",
            "now_mark",
            "qr",
            "language",
            "public",
        ]
        labels = {"name": _("Name"), "leagues": _("Leagues"), "mode": _("Mode")}
        widgets = {
            "mode": forms.RadioSelect,
            "leagues": LeaguePicker(
                group_by=_sport_group, noun=pgettext_lazy("after a number", "leagues selected")
            ),
            "seconds": PickList(single=True),
            "per_location": PickList(single=True),
            "results_per_location": PickList(single=True),
            "standings_top": PickList(single=True),
        }
        help_texts = {
            "per_location": _(
                "Up next keeps, per field or room, what is on now and the next ones."
            ),
            "now_mark": _("A NOW tag on the match or run that is on."),
            "qr": _("A QR code to the public schedule at the foot of the screen."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        leagues = self.fields["leagues"]
        leagues.queryset = self.scope.leagues.order_by("order", "name")
        leagues.error_messages["required"] = _("Tick at least one league.")
        if not choice.options():
            del self.fields["language"]

    def clean_panels(self):
        picked = self.cleaned_data["panels"]
        return [p for p, _ in PANELS if p in picked]


class ScreenGroupForm(_TournamentForm):
    class Meta:
        model = ScreenGroup
        fields = ["name", "configs"]
        widgets = {"configs": _config_picker()}
        labels = {"name": _("Name"), "configs": _("Shows")}
        help_texts = {
            "configs": _(
                "Several displays show one after another, on every TV of the group at once."
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.config_field("configs")


class ScreenForm(_TournamentForm):
    """One TV. "Shows" is the one choice between its own displays and a TV group; the model
    keeps both (``group`` set or not), so the displays a TV had wait while it follows a group."""

    SHOWS = (("own", _("Its own displays")), ("group", _("The same as a TV group")))
    shows = forms.ChoiceField(label=_("Shows"), choices=SHOWS, widget=forms.RadioSelect)
    field_order = ["name", "size", "orientation", "shows", "configs", "group"]

    class Meta:
        model = Screen
        fields = ["name", "size", "orientation", "group", "configs"]
        labels = {
            "name": _("Name"),
            "size": _("Size"),
            "orientation": _("Orientation"),
            "group": _("TV group"),
            "configs": _("Displays"),
        }
        widgets = {
            "size": forms.RadioSelect,
            "orientation": forms.RadioSelect,
            "group": PickList(single=True),
            "configs": _config_picker(),
        }
        help_texts = {
            "group": _("Every TV of the group shows the same page at the same moment."),
            "configs": _(
                "Several displays show one after another. "
                "With none, the TV waits until you give it one."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["shows"].initial = "group" if self.instance.group_id else "own"
        group = self.fields["group"]
        group.queryset = self.scope.groups
        group.empty_label = None
        self.config_field("configs")
        if not self.scope.groups.exists():
            # No TV group to follow: the one choice is hidden and the TV shows its own displays.
            self.fields["shows"].widget = forms.HiddenInput()

    def clean(self):
        data = super().clean()
        if data.get("shows") == "group":
            if not data.get("group"):
                self.add_error("group", _("Pick a TV group."))
            # Its own displays stay as they are: they show again when the TV leaves the group.
            data.pop("configs", None)
        else:
            # No display is allowed: the TV shows "nothing to show yet" until it gets one.
            data["group"] = None
        return data
