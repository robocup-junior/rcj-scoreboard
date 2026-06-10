"""Forms for the soccer inspection feature."""

from django import forms

from soccer.models import LeagueInspectionProfile


class LeagueInspectionProfileForm(forms.ModelForm):
    class Meta:
        model = LeagueInspectionProfile
        fields = ["category", "robots_per_team"]
