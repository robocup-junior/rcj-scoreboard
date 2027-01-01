"""The form of "Add a region that already has a committee", for site admins."""

from django import forms

from core.web.widgets import PickList
from regional import existing, invitations
from regional import leagues as regional_leagues

_DATE = {"type": "date"}


class ExistingRegionForm(forms.Form):
    """Which region of the scoreboard's list it is, the leagues it runs, when it was
    accredited if that is known, and the chair who is invited. Any address is taken: the form
    never looks up whether it has an account."""

    listed_as = forms.ChoiceField(
        label="Region",
        help_text="From the list of regions that tournaments are filed under.",
    )
    leagues = forms.MultipleChoiceField(
        label="Leagues",
        choices=regional_leagues.choices(),
        widget=PickList(noun="leagues selected", noun_one="league selected"),
        help_text="Every league the region runs.",
    )
    accredited_on = forms.DateField(
        required=False,
        label="Accredited on",
        widget=forms.DateInput(attrs=_DATE),
        help_text="Leave empty when the date is not known.",
    )
    chair_email = forms.EmailField(
        label="E-mail of the chair",
        help_text=(
            "The chair accepts an invitation, enters the rest of the board and can then call "
            "votes. Every seat entered this way is marked “Entered by hand”."
        ),
    )
    chair_branch = forms.ChoiceField(
        label="Branch of the chair", choices=regional_leagues.BRANCH_CHOICES
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["listed_as"].choices = [
            (entry.slug, entry.name) for entry in existing.addable()
        ]

    def clean(self):
        cleaned = super().clean()
        branch, chosen = cleaned.get("chair_branch"), cleaned.get("leagues")
        if branch and chosen and branch not in {regional_leagues.branch_of(key) for key in chosen}:
            self.add_error(
                "chair_branch",
                f"The region runs no {regional_leagues.BRANCH_NAMES[branch]} league. Pick the branch "
                "of one of its leagues, or add a league of that branch.",
            )
        return cleaned

    def save(self, by):
        """Add the region and invite its chair; the region, or None with the reason on the
        form when it was refused (nothing is kept then)."""
        cleaned = self.cleaned_data
        try:
            return existing.add_region(
                by,
                listed_as=cleaned["listed_as"],
                league_keys=cleaned["leagues"],
                accredited_on=cleaned["accredited_on"],
                chair_email=cleaned["chair_email"],
                chair_branch=cleaned["chair_branch"],
            )
        except (existing.Refused, invitations.Refused) as refused:
            self.add_error(None, str(refused))
            return None
