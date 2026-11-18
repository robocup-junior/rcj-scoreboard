from django import forms

from core.models import Team
from soccer.models import Module
from soccer.modules import normalize_mac


class _TeamsByLeagueIterator(forms.models.ModelChoiceIterator):
    """Teams as optgroups, one per league."""

    def __iter__(self):
        if self.field.empty_label is not None:
            yield ("", self.field.empty_label)
        groups = {}
        for team in self.queryset:
            groups.setdefault(team.league.name, []).append(self.choice(team))
        yield from groups.items()


class TeamByLeagueField(forms.ModelChoiceField):
    iterator = _TeamsByLeagueIterator


class ModuleForm(forms.ModelForm):
    DUPLICATE_MAC_ERROR = "This MAC is already registered for this tournament."

    class Meta:
        model = Module
        fields = ["mac_address", "team", "label"]
        field_classes = {"team": TeamByLeagueField}

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament or (
            self.instance.tournament if self.instance.tournament_id else None
        )
        # Hook for static/js/mac_scanner.js; inert on pages that do not load it.
        self.fields["mac_address"].widget.attrs["data-mac-scan"] = True
        team = self.fields["team"]
        team.required = False
        team.empty_label = "No team"
        team.label = "Team"
        self.fields["label"].label = "Label or robot number"
        self.fields["mac_address"].label = "MAC address"
        teams = Team.objects.select_related("league").order_by("league__name", "name")
        team.queryset = (
            teams.filter(league__tournament=self.tournament) if self.tournament else teams.none()
        )

    def clean_mac_address(self):
        # The Upper("mac_address") functional unique constraint is invisible to
        # ModelForm.validate_unique, so check duplicates here.
        mac = normalize_mac(self.cleaned_data["mac_address"])
        if self.tournament is not None:
            duplicates = Module.objects.filter(tournament=self.tournament, mac_address=mac)
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(self.DUPLICATE_MAC_ERROR)
        return mac
