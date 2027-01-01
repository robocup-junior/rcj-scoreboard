"""Inviting a person to a seat on the board by hand.

Major teams are not on this site, so nobody here could elect their representatives; a founder
or chair invites them by e-mail, and the seat is created when the person accepts. In a region
founded here the Junior representatives and both chairs are elected. A region that a site
admin added with its committee enters its whole board this way.
"""

from django import forms
from django.utils import timezone

from core.web.widgets import PickList
from regional import leagues
from regional.models import Seat

_DATE = {"type": "date"}


class SeatInviteForm(forms.Form):
    """An address and the seat it is invited to. Any address is taken: the form never looks
    up whether it has an account, and says the same for every one."""

    email = forms.EmailField(label="E-mail")
    role = forms.ChoiceField(widget=PickList(single=True, label="Role"))
    branch = forms.ChoiceField(
        choices=leagues.BRANCH_CHOICES, widget=PickList(single=True, label="Branch")
    )
    league = forms.ChoiceField(
        required=False,
        widget=PickList(single=True, label="League"),
        help_text="The league a representative speaks for. Leave empty for a member.",
    )
    starts_on = forms.DateField(label="First day of the term", widget=forms.DateInput(attrs=_DATE))

    def __init__(self, *args, region, **kwargs):
        self.region = region
        kwargs["initial"] = {"starts_on": timezone.localdate(), **kwargs.get("initial", {})}
        super().__init__(*args, **kwargs)
        #: Whether every seat is entered by hand here, the chairs and the Junior ones too.
        self.whole_board = region.added_with_committee
        roles = [Seat.Role.MEMBER, Seat.Role.LEAGUE_REP]
        offered = leagues.MAJOR_LEAGUES
        if self.whole_board:
            roles.append(Seat.Role.CHAIR)
            offered = leagues.LEAGUES
        else:
            # Only Major seats are given by hand, so there is nothing to pick.
            del self.fields["branch"]
            self.fields["league"].label = "Major league"
        self.fields["role"].choices = [(role.value, role.label) for role in roles]
        self.fields["league"].choices = [("", "No league"), *leagues.choices(offered)]

    def clean(self):
        cleaned = super().clean()
        if not self.whole_board:
            cleaned["branch"] = leagues.MAJOR
        league = cleaned.get("league")
        if cleaned.get("role") != Seat.Role.LEAGUE_REP:
            cleaned["league"] = ""
        elif not league:
            self.add_error("league", "Pick the league this person represents.")
        elif cleaned.get("branch") and leagues.branch_of(league) != cleaned["branch"]:
            self.add_error("league", "Pick a league of the branch you chose.")
        return cleaned

    def seat(self) -> dict:
        """The seat as ``regional.invitations.invite`` takes it."""
        return {name: self.cleaned_data[name] for name in ("role", "branch", "league", "starts_on")}
