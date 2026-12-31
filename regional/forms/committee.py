"""Entering a Major board member by hand.

Major teams are not on this site, so nobody here could elect their representatives; a founder
or chair enters them. Junior representatives and both chairs are elected.
"""

import datetime

from django import forms
from django.db import transaction
from django.utils import timezone

from core.models import User
from core.web.widgets import PickList
from regional import board, leagues, profiles
from regional.bylaws import template
from regional.models import Member, Region, Seat

_ROLES = [
    (Seat.Role.LEAGUE_REP.value, "League representative"),
    (Seat.Role.MEMBER.value, "Member"),
]
_DATE = {"type": "date"}


def default_end(region: Region, starts_on: datetime.date) -> datetime.date:
    """The last day of a representative's term that starts on ``starts_on``, per the bylaws."""
    settings, _ = template.in_force(region)
    return board.term_end(starts_on, settings["rep_term_years"])


class SeatByHandForm(forms.Form):
    email = forms.EmailField(
        label="Email of the person's account",
        help_text="The person needs an account on this site before they can be entered.",
    )
    name = forms.CharField(
        max_length=120,
        required=False,
        help_text="Needed when the person's account has no name yet.",
    )
    affiliation = forms.CharField(
        max_length=200,
        required=False,
        help_text=(
            "The university, club or company they belong to. "
            "Needed when the person has not filled in a profile yet."
        ),
    )
    role = forms.ChoiceField(choices=_ROLES, widget=PickList(single=True, label="Role"))
    league = forms.ChoiceField(
        label="Major league",
        required=False,
        choices=[("", "No league"), *leagues.choices(leagues.MAJOR_LEAGUES)],
        widget=PickList(single=True, label="Major league"),
        help_text="The league a representative speaks for. Leave empty for a member.",
    )
    starts_on = forms.DateField(label="First day of the term", widget=forms.DateInput(attrs=_DATE))
    ends_on = forms.DateField(
        label="Last day of the term",
        required=False,
        widget=forms.DateInput(attrs=_DATE),
        help_text=(
            "Leave empty for the term the bylaws in force give a league representative, "
            "counted from the first day."
        ),
    )

    def __init__(self, *args, region, **kwargs):
        self.region = region
        today = timezone.localdate()
        kwargs["initial"] = {
            "starts_on": today,
            "ends_on": default_end(region, today),
            **kwargs.get("initial", {}),
        }
        super().__init__(*args, **kwargs)

    def clean_email(self):
        email = self.cleaned_data["email"]
        self.user = User.objects.filter(email__iexact=email).first()
        if self.user is None:
            raise forms.ValidationError(
                f"No account with the email {email}. Ask the person to sign up on this site "
                "first, then enter them here."
            )
        return email

    def clean(self):
        cleaned = super().clean()
        user = getattr(self, "user", None)
        self.member = user and Member.objects.filter(region=self.region, user=user).first()
        if user and not user.get_full_name() and not cleaned.get("name"):
            self.add_error("name", "Enter this: the person's account has no name yet.")
        if user and profiles.of(user) is None and not cleaned.get("affiliation"):
            self.add_error("affiliation", "Enter this: the person has not filled in a profile yet.")
        representative = cleaned.get("role") == Seat.Role.LEAGUE_REP
        if representative and not cleaned.get("league"):
            self.add_error("league", "Pick the league this person represents.")
        if not representative:
            cleaned["league"] = ""
        starts_on = cleaned.get("starts_on")
        if starts_on and not cleaned.get("ends_on") and "ends_on" not in self.errors:
            cleaned["ends_on"] = default_end(self.region, starts_on)
        if starts_on and cleaned.get("ends_on") and cleaned["ends_on"] < starts_on:
            self.add_error("ends_on", "The last day cannot be before the first day.")
        return cleaned

    @transaction.atomic
    def save(self) -> Seat:
        data = self.cleaned_data
        profiles.fill_blanks(self.user, name=data["name"], affiliation=data["affiliation"])
        member = self.member or Member.objects.create(region=self.region, user=self.user)
        return Seat.objects.create(
            region=self.region,
            member=member,
            role=data["role"],
            branch=leagues.MAJOR,
            league=data["league"],
            starts_on=data["starts_on"],
            ends_on=data["ends_on"],
            by_hand=True,
        )
