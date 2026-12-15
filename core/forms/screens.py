"""Forms of the Screens pages: configurations, screen groups and screens."""

from django import forms

from core.calendar.screen_setting import DEFAULT_PANELS, PANELS
from core.concurrency import ModelForm
from core.models import Screen, ScreenConfig, ScreenGroup
from core.web.widgets import PickGroup, PickList


class LeaguePicker(PickList):
    """Leagues grouped under their sport, one tick per sport; each box carries the league's
    code (``data-abbrev``), which the live preview puts in the screen's link."""

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        option["attrs"]["data-abbrev"] = getattr(getattr(value, "instance", None), "abbrev", "")
        return option


def _sport_group(league) -> PickGroup:
    return PickGroup(league.get_league_type_display())


class _TournamentForm(ModelForm):
    """Pins the row to ``tournament`` and refuses a name another row of it already has. Its
    choices are the leagues, configurations and groups of ``scope``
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
            raise forms.ValidationError("This name is already taken. Try a different one.")
        return name

    def config_field(self, name):
        self.fields[name].queryset = self.scope.configs


def _config_picker():
    return PickList(noun="configurations selected", rows=8)


class ScreenConfigForm(_TournamentForm):
    panels = forms.MultipleChoiceField(
        choices=PANELS,
        initial=list(DEFAULT_PANELS),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Tick at least one panel."},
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
        ]
        widgets = {
            "mode": forms.RadioSelect,
            "leagues": LeaguePicker(group_by=_sport_group, noun="leagues selected"),
            "seconds": PickList(single=True),
            "per_location": PickList(single=True),
            "results_per_location": PickList(single=True),
            "standings_top": PickList(single=True),
        }
        help_texts = {
            "per_location": "Up next keeps, per field or room, what is on now and the next ones.",
            "now_mark": "A NOW tag on the match or run that is on.",
            "qr": "A QR code to the public schedule at the foot of the screen.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        leagues = self.fields["leagues"]
        leagues.queryset = self.scope.leagues.order_by("order", "name")
        leagues.error_messages["required"] = "Tick at least one league."

    def clean_panels(self):
        picked = self.cleaned_data["panels"]
        return [p for p, _ in PANELS if p in picked]


class ScreenGroupForm(_TournamentForm):
    class Meta:
        model = ScreenGroup
        fields = ["name", "configs"]
        widgets = {"configs": _config_picker()}
        help_texts = {"configs": "Several configurations show one after another."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.config_field("configs")


class ScreenForm(_TournamentForm):
    class Meta:
        model = Screen
        fields = ["name", "size", "orientation", "group", "configs"]
        widgets = {
            "size": forms.RadioSelect,
            "orientation": forms.RadioSelect,
            "group": PickList(single=True),
            "configs": _config_picker(),
        }
        help_texts = {
            "configs": (
                "Shown when the screen is in no group. "
                "Several configurations show one after another."
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        group = self.fields["group"]
        group.queryset = self.scope.groups
        group.empty_label = "No group"
        self.config_field("configs")
