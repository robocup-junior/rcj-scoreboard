"""Calling an election or a motion, and standing as a candidate."""

from django import forms

from core.web.widgets import PickList
from regional import board, leagues
from regional.models import Election, Option, Region

MOTION = "motion"


def callable_votes(region: Region) -> list:
    """What a manager can call, grouped for a pick list.

    Values are ``rep:<league>``, ``chair:<branch>`` and ``motion``.
    """
    reps = [
        (f"rep:{key}", f"{leagues.league_name(key)} representative")
        for key in region.leagues
        if leagues.branch_of(key) == leagues.JUNIOR
    ]
    chairs = [
        (f"chair:{branch}", f"{leagues.BRANCH_NAMES[branch]} chair")
        for branch in board.branches(region)
    ]
    groups = [
        ("Elected by the teams of a league", reps),
        ("Elected by the board members of a branch", chairs),
        ("Decided by the whole board", [(MOTION, "A motion")]),
    ]
    return [group for group in groups if group[1]]


class CallForm(forms.Form):
    """One form for the three kinds of vote; a motion also needs its title and text."""

    what = forms.ChoiceField(
        label="What is voted on",
        widget=PickList(single=True, label="What is voted on"),
    )
    title = forms.CharField(
        label="Title of the motion",
        max_length=200,
        required=False,
        help_text="Only for a motion: what the board decides, in a few words.",
    )
    text = forms.CharField(
        label="Text of the motion",
        required=False,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text="Only for a motion: the full wording the board votes Yes or No on.",
    )

    def __init__(self, *args, region: Region, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["what"].choices = callable_votes(region)

    def clean(self):
        data = super().clean()
        if data.get("what") == MOTION:
            for name in ("title", "text"):
                if not data.get(name):
                    self.add_error(name, "A motion needs this.")
        return data

    def called(self) -> dict:
        """The cleaned choice as ``kind`` plus ``league`` or ``branch``."""
        kind, _, value = self.cleaned_data["what"].partition(":")
        if kind == "rep":
            return {"kind": Election.Kind.LEAGUE_REP, "league": value}
        if kind == "chair":
            return {"kind": Election.Kind.CHAIR, "branch": value}
        return {"kind": Election.Kind.MOTION}


class StandForm(forms.Form):
    statement = forms.CharField(
        label="Why you stand",
        required=False,
        max_length=Option._meta.get_field("statement").max_length,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Optional. Voters read it next to your name, affiliation and short bio.",
    )
