"""The form a mentor registers a team with."""

from django import forms

from core.concurrency import ModelForm
from core.web.widgets import PickList
from regional import leagues
from regional.forms.founding import add_profile_fields
from regional.models import StandInTeam


class TeamForm(ModelForm):
    """A team with its institution: picked from the region's, or typed when it is not listed.
    A typed one is added as unclaimed, and the address given with it gets an invitation to
    claim it. The form never looks up whether that address has an account."""

    league = forms.ChoiceField(widget=PickList(single=True, label="League"))
    new_institution = forms.CharField(
        label="Name of your institution",
        max_length=200,
        required=False,
        help_text="It is added as not claimed: nobody acts for it yet.",
    )
    new_institution_email = forms.EmailField(
        label="E-mail of somebody who can act for it",
        required=False,
        help_text="Optional. That person gets an invitation to claim the institution.",
    )

    class Meta:
        model = StandInTeam
        fields = ("name", "league", "institution")
        labels = {"name": "Team name"}
        help_texts = {"institution": "The school, university or club the team belongs to."}
        widgets = {"institution": PickList(single=True, label="Institution")}

    def __init__(self, *args, region, person=None, **kwargs):
        """``person`` is the mentor when they have no part in the region yet; the form then
        asks who they are."""
        super().__init__(*args, **kwargs)
        self.region = region
        self.fields["league"].choices = [
            (league.key, leagues.league_name(league.key))
            for league in leagues.JUNIOR_LEAGUES
            if league.key in region.leagues
        ]
        self.fields["institution"].queryset = region.institutions.all()
        self.fields["institution"].required = False
        # Nobody's institution is guessed: the mentor picks one or types a new one.
        self.fields["institution"].widget.start_empty = True
        if person is not None:
            add_profile_fields(self, person)

    def clean_new_institution(self):
        return " ".join(self.cleaned_data["new_institution"].split())

    def clean(self):
        cleaned = super().clean()
        picked, typed = cleaned.get("institution"), cleaned.get("new_institution")
        if picked and typed:
            self.add_error(
                "new_institution", "Pick an institution from the list or type a new one, not both."
            )
        elif typed:
            if self.region.institutions.filter(name__iexact=typed).exists():
                self.add_error(
                    "new_institution",
                    f"{typed} is already in the list of {self.region.name}. Pick it there.",
                )
        elif not picked and "institution" not in self.errors:
            self.add_error(
                "institution",
                "Pick the institution the team belongs to, or type its name when it is not listed.",
            )
        if not typed:
            # An address left in the hidden part of the page invites nobody.
            cleaned["new_institution_email"] = ""
        taken = picked and StandInTeam.objects.filter(
            institution=picked,
            league=cleaned.get("league"),
            name__iexact=cleaned.get("name", ""),
        )
        if taken and taken.exists():
            self.add_error(
                "name", "This institution already has a team of that name in the league."
            )
        return cleaned
