"""The form a mentor registers a team with."""

from django import forms

from core.concurrency import ModelForm
from core.web.widgets import PickList
from regional import leagues
from regional.forms.founding import add_profile_fields
from regional.models import StandInTeam


class TeamForm(ModelForm):
    league = forms.ChoiceField(widget=PickList(single=True, label="League"))

    class Meta:
        model = StandInTeam
        fields = ("name", "league", "institution")
        labels = {"name": "Team name"}
        help_texts = {
            "institution": "Its account confirms that the team belongs to the institution."
        }
        widgets = {"institution": PickList(single=True, label="Institution")}

    def __init__(self, *args, region, person=None, **kwargs):
        """``person`` is the mentor when they have no part in the region yet; the form then
        asks who they are."""
        super().__init__(*args, **kwargs)
        self.fields["league"].choices = [
            (league.key, leagues.league_name(league.key))
            for league in leagues.JUNIOR_LEAGUES
            if league.key in region.leagues
        ]
        self.fields["institution"].queryset = region.institutions.all()
        if person is not None:
            add_profile_fields(self, person)

    def clean(self):
        cleaned = super().clean()
        taken = StandInTeam.objects.filter(
            institution=cleaned.get("institution"),
            league=cleaned.get("league"),
            name__iexact=cleaned.get("name", ""),
        )
        if taken.exists():
            self.add_error(
                "name", "This institution already has a team of that name in the league."
            )
        return cleaned
